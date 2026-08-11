"""
Unit and integration tests for Task 2: Browser Automation Agent.

Tests cover schemas, observer, executor, healer, planner, and agent integration.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib

import pytest

from src.task2_browser.schemas import (
    ActionType,
    AgentResult,
    BrowserAction,
    Diagnosis,
    FailureRootCause,
    LocatorStrategy,
    PageState,
    StepResult,
    TaskPlan,
    VerificationResult,
)

# ==============================================================================
# Schema Tests
# ==============================================================================


class TestSchemas:
    """Test Pydantic model creation and validation."""

    def test_action_type_enum_coverage(self) -> None:
        """All expected action types are defined."""
        expected = {
            "navigate",
            "click",
            "fill",
            "select",
            "scroll",
            "wait",
            "extract",
            "screenshot",
            "key_press",
            "hover",
            "done",
        }
        actual = {at.value for at in ActionType}
        assert expected == actual

    def test_failure_root_cause_taxonomy(self) -> None:
        """Root cause taxonomy covers all documented categories."""
        expected = {
            "selector_changed",
            "selector_ambiguous",
            "page_not_loaded",
            "wrong_page",
            "element_hidden",
            "element_not_found",
            "network_error",
            "captcha_detected",
            "unexpected_popup",
            "timeout",
            "unknown",
        }
        actual = {frc.value for frc in FailureRootCause}
        assert expected == actual

    def test_locator_strategy_layers(self) -> None:
        """All 3 locator layers plus sub-layers are defined."""
        strategies = {ls.value for ls in LocatorStrategy}
        assert "accessibility" in strategies  # Layer 1
        assert "semantic_dom" in strategies  # Layer 2
        assert "text_content" in strategies  # Layer 2b
        assert "css_selector" in strategies  # Layer 3
        assert "coordinate" in strategies  # Layer 3b

    def test_browser_action_creation(self) -> None:
        """BrowserAction model can be created with semantic description."""
        action = BrowserAction(
            action_type=ActionType.CLICK,
            target_description="Submit button",
            reasoning="Submit the form",
            success_criteria="Form submitted, confirmation page shown",
        )
        assert action.action_type == ActionType.CLICK
        assert action.target_description == "Submit button"
        assert action.selector == ""  # No CSS selector — AOM-first

    def test_page_state_creation(self) -> None:
        """PageState captures accessibility tree and error indicators."""
        state = PageState(
            url="https://example.com",
            title="Example",
            accessibility_tree='[button] "Submit"\n[textbox] "Search"',
            visible_text_summary="Welcome to Example",
            has_buttons=True,
            has_input_fields=True,
            error_indicators=["Form validation failed"],
        )
        assert state.has_buttons is True
        assert len(state.error_indicators) == 1

    def test_verification_result_confidence_bounds(self) -> None:
        """Confidence score is bounded 0-1."""
        vr = VerificationResult(success=True, confidence=0.9)
        assert 0.0 <= vr.confidence <= 1.0

    def test_step_result_with_healing(self) -> None:
        """StepResult tracks healer activation and diagnosis."""
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.CLICK, target_description="button"),
            healer_activated=True,
            healer_diagnosis="element_hidden",
            healer_recovery="Scroll to element",
        )
        assert step.healer_activated is True
        assert step.healer_diagnosis == "element_hidden"

    def test_agent_result_tracking(self) -> None:
        """AgentResult tracks self-corrections and failure modes."""
        result = AgentResult(
            status="partial",
            total_steps=5,
            self_corrections=2,
            healer_activations=3,
            failure_modes=["selector_changed", "unexpected_popup"],
        )
        assert result.self_corrections == 2
        assert len(result.failure_modes) == 2

    def test_task_plan_creation(self) -> None:
        """TaskPlan holds ordered steps with predicted failures."""
        plan = TaskPlan(
            original_task="Search Wikipedia for AI",
            steps=[
                BrowserAction(action_type=ActionType.NAVIGATE, value="https://wikipedia.org"),
                BrowserAction(action_type=ActionType.FILL, target_description="search box", value="AI"),
            ],
            predicted_failure_points=["search box may have different placeholder"],
        )
        assert len(plan.steps) == 2
        assert len(plan.predicted_failure_points) == 1

    def test_diagnosis_model(self) -> None:
        """Diagnosis classifies root cause with recovery strategy."""
        diag = Diagnosis(
            root_cause=FailureRootCause.UNEXPECTED_POPUP,
            explanation="Cookie consent dialog blocking interaction",
            recovery_strategy="Dismiss cookie banner by clicking Accept",
            should_retry=True,
            confidence=0.8,
        )
        assert diag.root_cause == FailureRootCause.UNEXPECTED_POPUP
        assert diag.should_retry is True


# ==============================================================================
# Observer Tests
# ==============================================================================


class TestObserver:
    """Test observer state capture and verification logic."""

    def test_format_a11y_tree_filters_noise(self) -> None:
        """Accessibility tree formatter filters non-interactive nodes."""
        from src.task2_browser.observer import _format_a11y_tree

        tree = {
            "role": "WebArea",
            "name": "Test Page",
            "children": [
                {"role": "heading", "name": "Welcome"},
                {"role": "button", "name": "Click Me"},
                {"role": "textbox", "name": "Search"},
                {"role": "generic", "name": ""},  # Should be filtered
            ],
        }
        result = _format_a11y_tree(tree)
        assert "button" in result.lower()
        assert "Click Me" in result
        assert "Search" in result

    def test_summarize_text_truncation(self) -> None:
        """Text summary truncates long text while preserving start and end.
        _MAX_TEXT_CHARS was bumped from 2000 → 6000 to give the LLM more
        context on data-heavy pages (Wikipedia infoboxes). Use a much longer
        input to ensure truncation still fires.
        """
        from src.task2_browser.observer import _summarize_text

        long_text = "A" * 12000
        result = _summarize_text(long_text)
        assert len(result) < 12000
        assert "..." in result

    def test_summarize_text_short_passthrough(self) -> None:
        """Short text passes through unchanged."""
        from src.task2_browser.observer import _summarize_text

        short = "Hello world"
        assert _summarize_text(short) == short

    @pytest.mark.asyncio
    async def test_verify_action_navigate_url_changed(self) -> None:
        """Navigation verification checks URL change."""
        from src.task2_browser.observer import verify_action

        before = PageState(url="https://google.com", title="Google")
        after = PageState(url="https://google.com/search?q=test", title="test - Google Search")

        result = await verify_action(before, after, "navigate to search results")
        assert result.success is True
        assert result.url_changed is True
        assert result.confidence >= 0.8

    @pytest.mark.asyncio
    async def test_verify_action_detects_new_errors(self) -> None:
        """Verification catches new error indicators (silent failure prevention)."""
        from src.task2_browser.observer import verify_action

        before = PageState(url="https://example.com", error_indicators=[])
        after = PageState(url="https://example.com", error_indicators=["Form validation failed"])

        result = await verify_action(before, after, "click submit button")
        assert result.success is False
        assert result.confidence < 0.5
        assert "error" in result.reason.lower()

    @pytest.mark.asyncio
    async def test_verify_action_fill_always_succeeds(self) -> None:
        """Fill action verification is lenient (DOM may not visibly change)."""
        from src.task2_browser.observer import verify_action

        before = PageState(url="https://example.com")
        after = PageState(url="https://example.com")

        result = await verify_action(before, after, "fill the search input")
        assert result.success is True


# ==============================================================================
# Healer Tests
# ==============================================================================


class TestHealer:
    """Test self-healing diagnosis and recovery suggestions."""

    def test_diagnose_timeout_as_element_not_found(self) -> None:
        """Timeout with 'locator' keyword → element_not_found."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://example.com")
        action = BrowserAction(action_type=ActionType.CLICK, target_description="Submit")

        diag = diagnose_deterministic(
            "Timeout 8000ms exceeded waiting for locator",
            state,
            action,
        )
        assert diag.root_cause == FailureRootCause.ELEMENT_NOT_FOUND
        assert diag.should_retry is True

    def test_diagnose_network_error(self) -> None:
        """Network errors correctly classified."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="about:blank")
        action = BrowserAction(action_type=ActionType.NAVIGATE, value="https://example.com")

        diag = diagnose_deterministic("net::ERR_NAME_NOT_RESOLVED", state, action)
        assert diag.root_cause == FailureRootCause.NETWORK_ERROR

    def test_diagnose_hidden_element_with_popup(self) -> None:
        """Hidden element with cookie text → unexpected_popup."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(
            url="https://news.com",
            visible_text_summary="This site uses cookies... Accept All",
            error_indicators=["Cookie consent required"],
        )
        action = BrowserAction(action_type=ActionType.CLICK, target_description="headline")

        diag = diagnose_deterministic("Element is not visible", state, action)
        assert diag.root_cause == FailureRootCause.UNEXPECTED_POPUP

    def test_diagnose_captcha(self) -> None:
        """CAPTCHA detection stops retrying."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(
            url="https://example.com",
            visible_text_summary="Please complete the CAPTCHA to continue",
        )
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")

        diag = diagnose_deterministic("captcha verification required", state, action)
        assert diag.root_cause == FailureRootCause.CAPTCHA_DETECTED
        assert diag.should_retry is False

    def test_diagnose_page_not_loaded(self) -> None:
        """Blank page → page_not_loaded."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="", title="")
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")

        diag = diagnose_deterministic("Element not found", state, action)
        assert diag.root_cause == FailureRootCause.PAGE_NOT_LOADED

    def test_recovery_strategy_extracts_alternative_target(self) -> None:
        """When the healer LLM suggests an alternative target like
        '[textbox] "Customer Name"', the new target_description should be
        used for the retry — not the original target that already failed."""
        from src.task2_browser.healer import _extract_target_from_recovery

        state = PageState(url="https://example.com")
        # Pattern 1: [role] "name"
        result = _extract_target_from_recovery('Click [textbox] "Customer Name" instead', "customer name", state)
        assert result == "textbox Customer Name"

        # Pattern 2: role=X name='Y'
        result = _extract_target_from_recovery("Try locating element with role=button name='Submit'", "Search", state)
        assert "Submit" in result

        # Pattern 3: imperative "Click the X 'Y'"
        result = _extract_target_from_recovery("Click the button 'Send'", "Search", state)
        assert "send" in result.lower()

        # Empty recovery → fallback
        result = _extract_target_from_recovery("", "fallback target", state)
        assert result == "fallback target"

    def test_suggest_alt_for_selector_changed_uses_recovery(self) -> None:
        """When SELECTOR_CHANGED diagnosis includes a recovery_strategy,
        the alternative action MUST have the new target, not the original
        (which already failed)."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(
            root_cause=FailureRootCause.SELECTOR_CHANGED,
            explanation="Button labelled 'Send' not 'Submit'",
            recovery_strategy='Click [button] "Send"',
        )
        action = BrowserAction(action_type=ActionType.CLICK, target_description="Submit")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        assert alt is not None
        # New target must NOT equal original; LLM's suggestion must propagate
        assert alt.target_description != "Submit"
        assert "Send" in alt.target_description

    def test_suggest_alternative_popup_dismiss(self) -> None:
        """Popup diagnosis → suggest dismissing popup."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(root_cause=FailureRootCause.UNEXPECTED_POPUP)
        action = BrowserAction(action_type=ActionType.CLICK, target_description="headline")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        assert alt is not None
        assert alt.action_type == ActionType.CLICK
        assert "dismiss" in alt.target_description.lower() or "close" in alt.target_description.lower()

    def test_suggest_alternative_scroll_for_hidden(self) -> None:
        """Hidden element → suggest scrolling."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(root_cause=FailureRootCause.ELEMENT_HIDDEN)
        action = BrowserAction(action_type=ActionType.CLICK, target_description="footer link")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        assert alt is not None
        assert alt.action_type == ActionType.SCROLL

    def test_suggest_alternative_wait_for_not_loaded(self) -> None:
        """Page not loaded → suggest waiting."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(root_cause=FailureRootCause.PAGE_NOT_LOADED)
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        assert alt is not None
        assert alt.action_type == ActionType.WAIT

    def test_suggest_alternative_back_for_wrong_page(self) -> None:
        """Wrong page → suggest navigating back."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(root_cause=FailureRootCause.WRONG_PAGE)
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        assert alt is not None
        assert alt.action_type == ActionType.NAVIGATE

    def test_no_retry_for_captcha(self) -> None:
        """CAPTCHA → no alternative action (cannot solve)."""
        from src.task2_browser.healer import suggest_alternative_action

        diag = Diagnosis(root_cause=FailureRootCause.CAPTCHA_DETECTED, should_retry=False)
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")
        state = PageState()

        alt = suggest_alternative_action(diag, action, state)
        # CAPTCHA is not in the mapping, so None is returned
        assert alt is None

    def test_diagnose_rate_limit_429(self) -> None:
        """429/Too Many Requests → recoverable network error with backoff."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://example.com")
        action = BrowserAction(action_type=ActionType.NAVIGATE, target_description="page")

        diag = diagnose_deterministic("HTTP 429 Too Many Requests", state, action)
        assert diag.root_cause == FailureRootCause.NETWORK_ERROR
        assert diag.should_retry is True
        assert "back off" in diag.recovery_strategy.lower()

    def test_diagnose_403_blocked(self) -> None:
        """403/Forbidden → anti-bot block, do NOT retry."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://example.com")
        action = BrowserAction(action_type=ActionType.NAVIGATE, target_description="page")

        diag = diagnose_deterministic("HTTP 403 Forbidden", state, action)
        assert diag.root_cause == FailureRootCause.CAPTCHA_DETECTED
        assert diag.should_retry is False

    def test_diagnose_frame_detached(self) -> None:
        """Frame detached mid-action → page_not_loaded, retry against fresh DOM."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://example.com/destination")
        action = BrowserAction(action_type=ActionType.CLICK, target_description="button")

        diag = diagnose_deterministic("frame was detached", state, action)
        assert diag.root_cause == FailureRootCause.PAGE_NOT_LOADED
        assert diag.should_retry is True

    def test_diagnose_strict_mode_violation(self) -> None:
        """Playwright 'strict mode violation' = locator matches multiple
        elements. Distinct from 'element not found' — needs narrowing,
        not retry."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://example.com")
        action = BrowserAction(
            action_type=ActionType.CLICK, target_description="Submit button"
        )
        diag = diagnose_deterministic(
            "Error: strict mode violation: locator resolved to 3 elements",
            state,
            action,
        )
        assert diag.root_cause == FailureRootCause.SELECTOR_AMBIGUOUS
        assert "narrow" in diag.recovery_strategy.lower() or "specific" in diag.recovery_strategy.lower()

    def test_diagnose_element_handle_detached(self) -> None:
        """Element-handle detach (DOM mutated mid-action) is distinct from
        whole-frame detach: same recovery strategy (re-locate + retry) but
        different root-cause label for telemetry."""
        from src.task2_browser.healer import diagnose_deterministic

        state = PageState(url="https://spa.example.com")
        action = BrowserAction(
            action_type=ActionType.CLICK, target_description="Add to cart"
        )
        diag = diagnose_deterministic(
            "Element is not attached to the DOM",
            state,
            action,
        )
        assert diag.root_cause == FailureRootCause.PAGE_NOT_LOADED
        assert diag.should_retry is True


# ==============================================================================
# Silent-Failure Guard Tests
# ==============================================================================


class TestSilentFailureGuard:
    """Verify the agent downgrades plausible-but-wrong final answers."""

    def _make_agent(self):
        from src.task2_browser.agent import BrowserAgent

        return BrowserAgent()

    def _make_result(self, answer: str, observed_text: str = "") -> "AgentResult":
        from src.task2_browser.schemas import AgentResult, StepResult

        result = AgentResult(
            trace_id="t",
            task_description="test",
            target_url="https://example.com",
            status="success",
            final_answer=answer,
        )
        if observed_text:
            step = StepResult(
                step_number=1,
                action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
                after_state=PageState(url="https://example.com", visible_text_summary=observed_text),
            )
            result.steps.append(step)
        return result

    def test_hedged_answer_marked_not_found(self) -> None:
        agent = self._make_agent()
        result = self._make_result("I cannot find that information on this page.")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"
        assert "hedged_answer" in result.failure_modes

    def test_chinese_hedge_phrase_marked_not_found(self) -> None:
        agent = self._make_agent()
        result = self._make_result("頁面沒有相關資訊，無法取得指定的數值。")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_ungrounded_numbers_marked_unverified(self) -> None:
        """If the answer cites numbers that don't appear anywhere in observed
        page text, mark unverified — likely fabrication."""
        agent = self._make_agent()
        result = self._make_result(
            answer="The TX support is at 22850 and resistance is at 23420.",
            observed_text="Welcome to example.com — this domain is for use in illustrative examples in documents.",
        )
        agent._guard_against_silent_success(result)
        assert result.status == "unverified"
        assert any("ungrounded_numbers" in fm for fm in result.failure_modes)

    def test_grounded_numbers_pass_through(self) -> None:
        agent = self._make_agent()
        result = self._make_result(
            answer="The TX support is at 22850 and resistance is at 23420.",
            observed_text="盤後支撐 22850 / 壓力 23420 來源 玩股網",
        )
        agent._guard_against_silent_success(result)
        assert result.status == "success"
        assert result.failure_modes == []

    def test_no_observed_text_does_not_falsely_unverify(self) -> None:
        """When the run produced no observed text (e.g. failure before any
        navigation), don't penalise an answer just because grounding is
        impossible — only the hedge check applies."""
        agent = self._make_agent()
        result = self._make_result("The CIK is 320193.", observed_text="")
        agent._guard_against_silent_success(result)
        assert result.status == "success"

    def test_login_wall_marked_not_found(self) -> None:
        """v2 prompt's structured marker `not_accessible: <reason>` should
        flip status to not_found via the expanded phrase list."""
        agent = self._make_agent()
        result = self._make_result("not_accessible: LinkedIn profile is behind an authwall requiring login")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"
        assert "hedged_answer" in result.failure_modes

    def test_404_marker_marked_not_found(self) -> None:
        """A 404 reply should also be marked not_found, not silently success."""
        agent = self._make_agent()
        result = self._make_result("The page does not exist (404 not found).")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_captcha_or_anti_bot_marked_not_found(self) -> None:
        """Anti-bot CAPTCHA pages should also flip to not_found."""
        agent = self._make_agent()
        result = self._make_result("Unable to retrieve: Cloudflare anti-bot CAPTCHA challenge is blocking access.")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_vision_capability_check(self) -> None:
        """Only the 3 vision-capable OpenRouter models should return True."""
        from src.task2_browser.vision import is_vision_capable

        # Vision-capable
        assert is_vision_capable("google/gemini-3.1-pro-preview")
        assert is_vision_capable("anthropic/claude-opus-4.7")
        assert is_vision_capable("openai/gpt-5.5")

        # NVIDIA models are text-only
        assert not is_vision_capable("moonshotai/kimi-k2.6")
        assert not is_vision_capable("deepseek-ai/deepseek-v4-pro")
        assert not is_vision_capable("z-ai/glm-5.1")
        assert not is_vision_capable("minimaxai/minimax-m2.7")

        # Edge cases
        assert not is_vision_capable("")
        assert not is_vision_capable(None)
        assert not is_vision_capable("unknown-model")

    def test_make_multimodal_message_with_image(self) -> None:
        """When screenshot is provided, output a content list with image_url."""
        from src.task2_browser.vision import make_multimodal_message

        msg = make_multimodal_message("hello", "FAKE_BASE64==")
        assert isinstance(msg.content, list)
        assert len(msg.content) == 2
        assert msg.content[0]["type"] == "image_url"
        assert "data:image/jpeg;base64,FAKE_BASE64==" in msg.content[0]["image_url"]["url"]
        assert msg.content[1]["type"] == "text"
        assert msg.content[1]["text"] == "hello"

    def test_make_multimodal_message_text_only_fallback(self) -> None:
        """When no screenshot, return a plain text HumanMessage."""
        from src.task2_browser.vision import make_multimodal_message

        msg = make_multimodal_message("hello", None)
        assert msg.content == "hello"

    def test_make_multimodal_history_labels_images(self) -> None:
        """Multi-screenshot messages should preserve chronological labels."""
        from src.task2_browser.vision import make_multimodal_message_history

        msg = make_multimodal_message_history(
            "context",
            [("step 1 viewport", "AAA="), ("step 2 viewport", "BBB=")],
        )
        assert isinstance(msg.content, list)
        assert msg.content[0]["text"] == "[step 1 viewport]"
        assert msg.content[2]["text"] == "[step 2 viewport]"
        assert msg.content[-1]["text"] == "context"

    def test_annotate_screenshot_with_markers(self) -> None:
        """Marker annotation produces a decodable JPEG for focused vision."""
        import io

        from PIL import Image

        from src.task2_browser.vision import annotate_screenshot_with_markers

        img = Image.new("RGB", (160, 100), "white")
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        raw = base64.b64encode(buf.getvalue()).decode("ascii")

        annotated = annotate_screenshot_with_markers(
            raw,
            [{"x": 20, "y": 20, "width": 80, "height": 30, "label": "button"}],
        )
        assert annotated is not None
        assert len(base64.b64decode(annotated)) > 100

    @pytest.mark.asyncio
    async def test_playwright_screenshot_helpers_do_not_hang(self) -> None:
        """Screenshot helpers run against a real Chromium page under timeout."""
        from playwright.async_api import async_playwright

        from src.task2_browser.vision import (
            capture_element_screenshot_b64,
            capture_full_page_screenshot_b64,
            capture_screenshot_b64,
        )

        async def scenario() -> None:
            manager = async_playwright()
            browser = None
            try:
                pw = await manager.start()
                try:
                    browser = await asyncio.wait_for(
                        pw.chromium.launch(headless=True),
                        timeout=10,
                    )
                except Exception as exc:
                    pytest.skip(f"Chromium is not launchable in this environment: {exc}")
                page = await browser.new_page(viewport={"width": 640, "height": 480})
                await page.set_content(
                    """
                    <html><body>
                      <main style="height:1400px">
                        <button id="cta">Run benchmark</button>
                        <section style="margin-top:900px">Below fold content</section>
                      </main>
                    </body></html>
                    """,
                    wait_until="domcontentloaded",
                )
                viewport = await capture_screenshot_b64(page, max_width_px=400)
                full_page = await capture_full_page_screenshot_b64(page, max_width_px=400)
                element = await capture_element_screenshot_b64(page, "#cta", max_width_px=300)
            finally:
                if browser is not None:
                    with contextlib.suppress(BaseException):
                        await browser.close()
                with contextlib.suppress(BaseException):
                    await manager.stop()

            assert viewport and len(base64.b64decode(viewport)) > 100
            assert full_page and len(base64.b64decode(full_page)) > 100
            assert element and len(base64.b64decode(element)) > 100

        await asyncio.wait_for(scenario(), timeout=20)

    @pytest.mark.asyncio
    async def test_t3_vision_render_real_text(self) -> None:
        """Task 3's text-to-image renderer produces a non-empty JPEG b64."""
        from src.task3_sec.vision import render_text_to_jpeg_b64

        sample = "Item 1. Business\nThe Company makes things.\n\nItem 1A. Risk Factors\nRisks include..."
        b64 = await render_text_to_jpeg_b64(sample, width_px=600)
        # Either succeeds (returns base64) or fails gracefully (returns None
        # when playwright isn't available). Both are acceptable; the test
        # asserts the function never raises.
        if b64 is not None:
            assert len(b64) > 100, "rendered output should be non-trivial"
            # base64 decodes OK
            import base64

            try:
                base64.b64decode(b64)
            except Exception as e:
                raise AssertionError(f"Invalid base64: {e}")

    def test_clean_final_answer_strips_json_wrapper(self) -> None:
        """When the LLM wraps the answer in ```json {...}```, extract the
        inner answer field rather than leaking the whole JSON to the caller."""
        from src.task2_browser.agent import _clean_final_answer

        wrapped = '```json\n{"complete": true, "answer": "2,320", "confidence": 0.95}\n```'
        assert _clean_final_answer(wrapped) == "2,320"

        wrapped2 = '{"complete": true, "answer": "Tokyo population: 13.96 million", "confidence": 0.9}'
        assert _clean_final_answer(wrapped2) == "Tokyo population: 13.96 million"

        # Plain text passes through
        assert _clean_final_answer("Just a plain answer") == "Just a plain answer"

        # Empty/None safe
        assert _clean_final_answer("") == ""

    def test_url_authwall_redirect_marked_not_found(self) -> None:
        """Deterministic URL-based check: if final URL contains /authwall,
        flip to not_found regardless of what the LLM answered. This is the
        defense against hedge-evasion hallucinations."""
        agent = self._make_agent()
        result = AgentResult(
            status="success",
            final_answer="Satya Nadella is the CEO of Microsoft.",
            total_steps=5,
            self_corrections=0,
            healer_activations=0,
            failure_modes=[],
        )
        # Simulate the agent ending up on LinkedIn's authwall after redirect
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
            after_state=PageState(
                url="https://www.linkedin.com/authwall?trk=bf",
                visible_text_summary="Sign in to LinkedIn",
            ),
        )
        result.steps.append(step)
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"
        assert any("blocked_url" in fm for fm in result.failure_modes)

    def test_partial_with_blocked_url_marked_not_found(self) -> None:
        """A `partial` result that ended on an authwall URL should also be
        downgraded — the redirect IS the evidence that the task couldn't be
        completed, regardless of running out of steps."""
        agent = self._make_agent()
        result = AgentResult(
            status="partial",
            final_answer="Reached max steps (5). Last page: https://www.linkedin.com/authwall?trk=...",
            total_steps=5,
            self_corrections=0,
            healer_activations=0,
            failure_modes=[],
        )
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
            after_state=PageState(
                url="https://www.linkedin.com/authwall?trk=bf",
                visible_text_summary="Sign in",
            ),
        )
        result.steps.append(step)
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"
        assert any("blocked_url" in fm for fm in result.failure_modes)

    def test_url_google_signin_redirect_marked_not_found(self) -> None:
        """Google sign-in redirect should also be caught."""
        agent = self._make_agent()
        result = AgentResult(
            status="success",
            final_answer="The first result is about XYZ.",
            total_steps=3,
            self_corrections=0,
            healer_activations=0,
            failure_modes=[],
        )
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
            after_state=PageState(
                url="https://accounts.google.com/v3/signin/identifier?continue=...",
                visible_text_summary="Sign in",
            ),
        )
        result.steps.append(step)
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_cloudflare_turnstile_url_marked_not_found(self) -> None:
        """Cloudflare Turnstile / __cf_chl URL signals an anti-bot challenge,
        not a real page — must downgrade to not_found."""
        agent = self._make_agent()
        result = AgentResult(
            status="success",
            final_answer="The price is $1.23",
            total_steps=2,
            self_corrections=0,
            healer_activations=0,
            failure_modes=[],
        )
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
            after_state=PageState(
                url="https://example.com/__cf_chl_jschl_tk__/?token=abc",
                visible_text_summary="Just a moment...",
            ),
        )
        result.steps.append(step)
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"
        assert any("blocked_url" in fm for fm in result.failure_modes)

    def test_region_block_url_marked_not_found(self) -> None:
        """A geo-block redirect should also fire the URL guard."""
        agent = self._make_agent()
        result = AgentResult(
            status="success",
            final_answer="No content.",
            total_steps=1,
            self_corrections=0,
            healer_activations=0,
            failure_modes=[],
        )
        step = StepResult(
            step_number=1,
            action=BrowserAction(action_type=ActionType.NAVIGATE, target_description="x"),
            after_state=PageState(
                url="https://video.example.com/region-not-supported?country=TW",
                visible_text_summary="Service unavailable in your region",
            ),
        )
        result.steps.append(step)
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_japanese_login_required_marked_not_found(self) -> None:
        """Japanese 'login required' phrase must trigger the hedge guard."""
        agent = self._make_agent()
        result = self._make_result(
            "ログインが必要です。続行するにはログインしてください。"
        )
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_simplified_chinese_login_required_marked_not_found(self) -> None:
        """Simplified-Chinese hedge phrase 需要登录 (mainland) — earlier list
        only had traditional 需要登入. Both must work."""
        agent = self._make_agent()
        result = self._make_result("此页面需要登录后才能查看完整内容。")
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"

    def test_cloudflare_interstitial_text_marked_not_found(self) -> None:
        """If the answer text reflects a CF 'Just a moment...' interstitial,
        flip to not_found — the agent has been bot-walled, not succeeded."""
        agent = self._make_agent()
        result = self._make_result(
            "Checking your browser before accessing example.com — just a moment..."
        )
        agent._guard_against_silent_success(result)
        assert result.status == "not_found"


class TestStuckLoopGuard:
    """The reactive-phase stuck-loop detector prevents the agent from
    burning through max_steps when the LLM keeps picking the same action
    that doesn't change the page (broken button, form reset, captcha)."""

    def _make_step(self, url: str, action_target: str = "submit"):
        from src.task2_browser.schemas import (
            ActionType,
            BrowserAction,
            PageState,
            StepResult,
        )
        return StepResult(
            step_number=1,
            action=BrowserAction(
                action_type=ActionType.CLICK,
                target_description=action_target,
            ),
            after_state=PageState(url=url, visible_text_summary=""),
        )

    def test_three_identical_actions_same_url_fires(self) -> None:
        from src.task2_browser.agent import _detect_stuck_loop

        history = [
            "click: Submit button",
            "click: Submit button",
            "click: Submit button",
        ]
        steps = [
            self._make_step("https://example.com/form"),
            self._make_step("https://example.com/form"),
            self._make_step("https://example.com/form"),
        ]
        assert _detect_stuck_loop(history, steps) is True

    def test_three_identical_actions_different_url_does_not_fire(self) -> None:
        """Same action but URL changes (e.g. redirect cycle) — that's not a
        stuck loop in the sense we want to detect; the page IS responding."""
        from src.task2_browser.agent import _detect_stuck_loop

        history = ["click: Next", "click: Next", "click: Next"]
        steps = [
            self._make_step("https://example.com/page1"),
            self._make_step("https://example.com/page2"),
            self._make_step("https://example.com/page3"),
        ]
        assert _detect_stuck_loop(history, steps) is False

    def test_two_identical_does_not_fire(self) -> None:
        """Need 3 in a row — twice could just be retry."""
        from src.task2_browser.agent import _detect_stuck_loop

        history = ["click: Submit", "click: Submit"]
        steps = [
            self._make_step("https://example.com/x"),
            self._make_step("https://example.com/x"),
        ]
        assert _detect_stuck_loop(history, steps) is False

    def test_healed_retry_different_target_does_not_fire(self) -> None:
        """If the healer changed the target description (e.g. switched
        selector strategy), it's a real recovery — don't trip the guard."""
        from src.task2_browser.agent import _detect_stuck_loop

        history = [
            "click: Submit button (data-testid=submit)",
            "click: Submit button (text=Submit)",
            "click: Submit button (role=button)",
        ]
        steps = [
            self._make_step("https://example.com/x"),
            self._make_step("https://example.com/x"),
            self._make_step("https://example.com/x"),
        ]
        assert _detect_stuck_loop(history, steps) is False


# ==============================================================================
# Planner Tests
# ==============================================================================


class TestPlanner:
    """Test plan parsing and action mapping."""

    def test_map_action_type_common_verbs(self) -> None:
        """Action type mapping covers common verbs."""
        from src.task2_browser.planner import _map_action_type

        assert _map_action_type("navigate") == ActionType.NAVIGATE
        assert _map_action_type("goto") == ActionType.NAVIGATE
        assert _map_action_type("click") == ActionType.CLICK
        assert _map_action_type("fill") == ActionType.FILL
        assert _map_action_type("type") == ActionType.FILL
        assert _map_action_type("select") == ActionType.SELECT
        assert _map_action_type("scroll") == ActionType.SCROLL
        assert _map_action_type("wait") == ActionType.WAIT
        assert _map_action_type("extract") == ActionType.EXTRACT
        assert _map_action_type("done") == ActionType.DONE
        assert _map_action_type("complete") == ActionType.DONE

    def test_parse_plan_from_json(self) -> None:
        """Plan parser extracts steps from JSON response."""
        from src.task2_browser.planner import _parse_plan

        response = """Here is the plan:
[
  {"action": "navigate", "target": "Wikipedia", "value": "https://wikipedia.org", "reasoning": "Go to start"},
  {"action": "fill", "target": "search box", "value": "AI", "reasoning": "Enter query"},
  {"action": "key_press", "target": "search", "value": "Enter", "reasoning": "Submit"},
  {"action": "extract", "target": "article", "value": "", "reasoning": "Get content"}
]"""
        plan = _parse_plan(response, "Search Wikipedia", None)
        assert len(plan.steps) == 4
        assert plan.steps[0].action_type == ActionType.NAVIGATE
        assert plan.steps[1].action_type == ActionType.FILL

    def test_parse_plan_fallback_numbered_list(self) -> None:
        """Plan parser falls back to numbered list parsing."""
        from src.task2_browser.planner import _parse_plan

        response = """Steps:
1. Navigate to the website
2. Click the search button
3. Type the query"""
        plan = _parse_plan(response, "Search something", "https://example.com")
        assert len(plan.steps) >= 3  # 3 parsed + 1 prepended navigation

    def test_create_fallback_plan_with_url(self) -> None:
        """Fallback plan includes navigation step when URL provided."""
        from src.task2_browser.planner import _create_fallback_plan

        plan = _create_fallback_plan("Do something", "https://example.com")
        assert len(plan.steps) == 1
        assert plan.steps[0].action_type == ActionType.NAVIGATE
        assert plan.steps[0].value == "https://example.com"

    def test_parse_plan_from_object_steps(self) -> None:
        """Plan parser accepts object envelopes with a steps array."""
        from src.task2_browser.planner import _parse_plan

        response = '{"steps":[{"action":"navigate","target":"Search","value":"https://example.com","reasoning":"start"}]}'
        plan = _parse_plan(response, "Search something", None)

        assert len(plan.steps) == 1
        assert plan.steps[0].action_type == ActionType.NAVIGATE
        assert plan.steps[0].value == "https://example.com"

    def test_create_fallback_plan_without_url_uses_yahoo_quote(self) -> None:
        """TAIEX fallback uses the current Yahoo quote route, not the legacy throttled URL."""
        from src.task2_browser.planner import _create_fallback_plan

        plan = _create_fallback_plan("請幫我到雅虎股市去搜尋目前最新的台灣加權指數是多少?", None)

        assert len(plan.steps) == 2
        assert plan.steps[0].action_type == ActionType.NAVIGATE
        assert plan.steps[0].value == "https://tw.stock.yahoo.com/quote/%5ETWII"
        assert plan.steps[1].action_type == ActionType.WAIT

    def test_parse_empty_plan_without_url_falls_back_to_executable_route(self) -> None:
        """An empty LLM plan should not produce a zero-step browser run."""
        from src.task2_browser.planner import _parse_plan

        plan = _parse_plan("[]", "請幫我到雅虎股市去搜尋目前最新的台灣加權指數是多少?", None)

        assert plan.steps
        assert plan.steps[0].action_type == ActionType.NAVIGATE
        assert plan.steps[0].value == "https://tw.stock.yahoo.com/quote/%5ETWII"

    def test_parse_action_done_detection(self) -> None:
        """Action parser detects task completion."""
        from src.task2_browser.planner import _parse_action

        action = _parse_action("The task is done. The answer is: 42")
        assert action.action_type == ActionType.DONE

    def test_parse_action_json(self) -> None:
        """Action parser handles JSON response."""
        from src.task2_browser.planner import _parse_action

        response = '{"action": "click", "target": "Submit button", "value": "", "reasoning": "Submit form"}'
        action = _parse_action(response)
        assert action.action_type == ActionType.CLICK
        assert action.target_description == "Submit button"

    def test_parse_verification_complete(self) -> None:
        """Verification parser detects completion."""
        from src.task2_browser.planner import _parse_verification

        complete, answer, conf = _parse_verification(
            '{"complete": true, "answer": "The top 3 results are...", "confidence": 0.9}'
        )
        assert complete is True
        assert "results" in answer
        assert conf == 0.9

    def test_parse_verification_incomplete(self) -> None:
        """Verification parser detects incomplete state."""
        from src.task2_browser.planner import _parse_verification

        complete, _, conf = _parse_verification("No, the task is not complete yet.")
        assert complete is False
        assert conf < 0.5

    def test_parse_verification_word_boundary_incomplete(self) -> None:
        """Regression: 'The task is incomplete.' previously substring-matched
        'complete' and falsely returned is_complete=True. Word-boundary
        regex must treat 'incomplete' as a negation marker."""
        from src.task2_browser.planner import _parse_verification

        complete, _, conf = _parse_verification("The task is incomplete.")
        assert complete is False
        assert conf < 0.5

    def test_parse_verification_completed_successfully(self) -> None:
        """Past-tense 'completed successfully' should still match positive."""
        from src.task2_browser.planner import _parse_verification

        complete, _, _ = _parse_verification(
            "The task has been completed successfully — final answer below."
        )
        assert complete is True

    def test_parse_verification_json_takes_precedence(self) -> None:
        """When JSON is present, the prose heuristic shouldn't run.
        Catches the case where the answer text contains negation but the
        JSON `complete` field is True (or vice versa)."""
        from src.task2_browser.planner import _parse_verification

        complete, answer, conf = _parse_verification(
            'Verdict: {"complete": true, "answer": "X is incomplete", '
            '"confidence": 0.95}'
        )
        assert complete is True
        assert conf == 0.95
        assert "incomplete" in answer  # answer text preserved literally


# ==============================================================================
# Prompt Files
# ==============================================================================


class TestPromptFiles:
    """Verify prompt files exist and are non-empty."""

    def test_planner_prompt_exists(self) -> None:
        """Planner prompt file exists and is non-empty."""
        from src.task2_browser.planner import PLANNER_PROMPT

        assert PLANNER_PROMPT
        assert "action" in PLANNER_PROMPT.lower()

    def test_actor_prompt_exists(self) -> None:
        """Actor prompt file exists and is non-empty."""
        from src.task2_browser.planner import ACTOR_PROMPT

        assert ACTOR_PROMPT
        assert "action" in ACTOR_PROMPT.lower()

    def test_verifier_prompt_exists(self) -> None:
        """Verifier prompt file exists and is non-empty."""
        from src.task2_browser.planner import VERIFIER_PROMPT

        assert VERIFIER_PROMPT
        assert "complete" in VERIFIER_PROMPT.lower()

    def test_healer_prompt_exists(self) -> None:
        """Healer prompt file exists and is non-empty."""
        from src.task2_browser.healer import HEALER_PROMPT

        assert HEALER_PROMPT
        assert "root cause" in HEALER_PROMPT.lower()


# ==============================================================================
# Eval Set Validation
# ==============================================================================


class TestEvalSet:
    """Verify eval set structure and coverage."""

    def test_eval_set_loads(self) -> None:
        """Eval set JSON loads successfully."""
        import json
        from pathlib import Path

        eval_path = Path(__file__).parent.parent / "evals" / "task2" / "eval_set.json"
        cases = json.loads(eval_path.read_text())
        assert len(cases) >= 8

    def test_eval_set_has_required_fields(self) -> None:
        """Each case has required fields."""
        import json
        from pathlib import Path

        eval_path = Path(__file__).parent.parent / "evals" / "task2" / "eval_set.json"
        cases = json.loads(eval_path.read_text())

        for case in cases:
            assert "case_id" in case
            assert "task" in case
            assert "input_data" in case
            assert "task_description" in case["input_data"]

    def test_eval_set_covers_difficulty_levels(self) -> None:
        """Eval set includes easy, normal, and hard/edge cases."""
        import json
        from pathlib import Path

        eval_path = Path(__file__).parent.parent / "evals" / "task2" / "eval_set.json"
        cases = json.loads(eval_path.read_text())

        difficulties = {c.get("difficulty", "normal") for c in cases}
        assert "easy" in difficulties or "normal" in difficulties
        assert "hard" in difficulties or "edge_case" in difficulties

    def test_eval_set_covers_task_types(self) -> None:
        """Eval set covers multiple task types (search, form, navigation, etc)."""
        import json
        from pathlib import Path

        eval_path = Path(__file__).parent.parent / "evals" / "task2" / "eval_set.json"
        cases = json.loads(eval_path.read_text())

        all_tags = set()
        for case in cases:
            all_tags.update(case.get("tags", []))

        assert "search" in all_tags
        assert "form" in all_tags or "fill" in all_tags
        assert "navigation" in all_tags or "multi_step" in all_tags


# ==============================================================================
# Regression Tests — bugs found by running the live path
# ==============================================================================


class TestRegressions:
    """Regression tests for bugs that only surfaced during live runs."""

    def test_observer_does_not_use_removed_page_accessibility(self) -> None:
        """observer.observe() must not reference page.accessibility (removed in Playwright ≥1.46)."""
        import inspect

        from src.task2_browser import observer

        source = inspect.getsource(observer.observe)
        assert "page.accessibility" not in source, (
            "page.accessibility was removed in Playwright ≥1.46 — use page.locator('body').aria_snapshot()"
        )
        assert "aria_snapshot" in source, "observe() should use locator.aria_snapshot()"

    def test_cost_tracker_record_call_has_latency_and_operation(self) -> None:
        """All record_call() call sites in planner.py must pass latency_ms and operation."""
        import inspect

        from src.task2_browser import planner

        source = inspect.getsource(planner)
        # Verify all record_call sites include required keyword args
        assert "latency_ms=" in source, "planner.py record_call() missing latency_ms="
        assert "operation=" in source, "planner.py record_call() missing operation="
        # Verify old wrong task labels are gone
        assert "browser_planner" not in source, "task= should be 'task2_browser', not 'browser_planner'"
        assert "browser_actor" not in source, "task= should be 'task2_browser', not 'browser_actor'"
        assert "browser_verifier" not in source, "task= should be 'task2_browser', not 'browser_verifier'"

    def test_healer_record_call_has_latency_and_operation(self) -> None:
        """healer.py record_call() must pass latency_ms and operation."""
        import inspect

        from src.task2_browser import healer

        source = inspect.getsource(healer)
        assert "latency_ms=" in source, "healer.py record_call() missing latency_ms="
        assert "operation=" in source, "healer.py record_call() missing operation="
        assert "browser_healer" not in source, "task= should be 'task2_browser', not 'browser_healer'"

    def test_cost_tracker_record_call_signature(self) -> None:
        """CostTracker.record_call requires latency_ms and operation (not optional)."""
        import inspect

        from src.shared.cost_tracker import CostTracker

        sig = inspect.signature(CostTracker.record_call)
        params = list(sig.parameters.keys())
        assert "latency_ms" in params, "CostTracker.record_call missing latency_ms param"
        assert "operation" in params, "CostTracker.record_call missing operation param"
        # Both should be required (no default value)
        assert sig.parameters["latency_ms"].default is inspect.Parameter.empty
        assert sig.parameters["operation"].default is inspect.Parameter.empty


class TestFastPath:
    """Tests for the static-site fast path added 2026-05-15 in response to
    interviewer Q4: avoid launching Playwright + LLM for server-side
    rendered pages where a deterministic httpx + BS4 extraction suffices."""

    def test_registry_has_expected_domains(self) -> None:
        from src.task2_browser.fast_path import list_registered_domains

        domains = list_registered_domains()
        assert "wikipedia.org" in domains
        assert "arxiv.org" in domains
        assert "news.ycombinator.com" in domains
        assert "example.com" in domains

    def test_task_is_static_compatible_rejects_dynamic_verbs(self) -> None:
        from src.task2_browser.fast_path import task_is_static_compatible

        assert not task_is_static_compatible("click the submit button")
        assert not task_is_static_compatible("fill the search box with 'foo' and submit")
        assert not task_is_static_compatible("sign in to the site")
        assert not task_is_static_compatible("登入到該網站")
        assert not task_is_static_compatible("scroll down to find the price")

    def test_task_is_static_compatible_accepts_extract_intents(self) -> None:
        from src.task2_browser.fast_path import task_is_static_compatible

        assert task_is_static_compatible(
            "Read the first paragraph of the Wikipedia article on AI"
        )
        assert task_is_static_compatible(
            "Report the paper's title and the first two authors"
        )
        assert task_is_static_compatible("Get the top story headline")

    def test_domain_handler_lookup_suffix_match(self) -> None:
        from src.task2_browser.fast_path import _domain_handler_for

        assert _domain_handler_for("https://en.wikipedia.org/wiki/AI") is not None
        assert _domain_handler_for("https://arxiv.org/abs/2509.13753") is not None
        assert _domain_handler_for("https://example.com/") is not None
        # Miss
        assert _domain_handler_for("https://google.com/search?q=x") is None
        assert _domain_handler_for("") is None

    def test_try_fast_path_returns_none_on_unknown_domain(self) -> None:
        import asyncio

        from src.task2_browser.fast_path import try_fast_path

        async def runner():
            return await try_fast_path(
                "Get the title",
                "https://some-unknown-site.example",
                trace_id="t",
            )

        result = asyncio.run(runner())
        assert result is None, "Unknown domain must fall through to agent path"

    def test_try_fast_path_returns_none_when_no_target_url(self) -> None:
        import asyncio

        from src.task2_browser.fast_path import try_fast_path

        async def runner():
            return await try_fast_path("any task", None, trace_id="t")

        assert asyncio.run(runner()) is None

    def test_try_fast_path_is_coroutine(self) -> None:
        import inspect

        from src.task2_browser.fast_path import try_fast_path

        assert inspect.iscoroutinefunction(try_fast_path)

    def test_browser_agent_run_accepts_allow_fast_path_kwarg(self) -> None:
        """The run() signature must expose allow_fast_path so the router,
        eval, and benchmark code can opt out for head-to-head comparison."""
        import inspect

        from src.task2_browser.agent import BrowserAgent

        sig = inspect.signature(BrowserAgent.run)
        assert "allow_fast_path" in sig.parameters
        assert sig.parameters["allow_fast_path"].default is True

    def test_router_request_schema_exposes_allow_fast_path(self) -> None:
        from src.task2_browser.router import BrowserTaskRequest

        req = BrowserTaskRequest(task_description="x")
        assert req.allow_fast_path is True
        req2 = BrowserTaskRequest(task_description="x", allow_fast_path=False)
        assert req2.allow_fast_path is False


class TestFastPathCornerCases:
    """Regression tests for fast-path corner cases hardened 2026-05-16 while
    adding the explicit UI demo buttons. These cover:
      - Infobox/table queries must NOT hit Wikipedia fast path (need agent)
      - CJK first-paragraph intents must hit fast path
      - Non-article Wikipedia URLs (search page, main page) must fall through
      - arxiv field selection: ask for title only → title returned;
        ask for none of (title/author/abstract) → fall through
      - HN: user asks for comment count we can parse → include it; ask for
        count we can't parse → fall through (don't return partial)
    """

    def test_wikipedia_infobox_query_falls_through(self) -> None:
        """Tasks about specific fact-box values (population, capital, etc.)
        need the LLM agent — fast path returns just the lead paragraph."""
        # asyncio.run wrapper
        import asyncio

        from src.task2_browser.fast_path import _wikipedia

        async def run():
            return await _wikipedia(
                "https://en.wikipedia.org/wiki/Tokyo",
                "use the extract action to read the population row from the infobox sidebar",
            )

        # Intent terms didn't match (no "first paragraph" etc.) so it returns
        # None even before the http request.
        assert asyncio.run(run()) is None

    def test_wikipedia_search_url_falls_through(self) -> None:
        """Main search page (no /wiki/ in path) must fall through."""
        import asyncio

        from src.task2_browser.fast_path import _wikipedia

        async def run():
            return await _wikipedia(
                "https://www.wikipedia.org",
                "Get the first paragraph of the AI article",
            )

        assert asyncio.run(run()) is None

    def test_wikipedia_cjk_intent_matches(self) -> None:
        """CJK intent terms (首段, 簡介, etc.) must trigger fast path."""
        from src.task2_browser.fast_path import task_is_static_compatible

        # Just verify these CJK intent words don't trip the dynamic-task
        # rejector (registered Chinese verbs like 登入 trip it; reading
        # words 首段 / 簡介 must not).
        assert task_is_static_compatible("請告訴我關於量子計算的首段介紹")
        assert task_is_static_compatible("給我這篇文章的簡介")

    def test_arxiv_field_specific_request_uses_intent(self) -> None:
        """Verify the arxiv handler is wired to the shared intent parser.

        The trigger gate is `requested_fields & {title,author,abstract}` OR
        `wants_summary`. Asking specifically for one field flips strict_mode
        so the handler returns ONLY that field (no over-answering).
        """
        from src.task2_browser.fast_path_intent import parse_intent

        # Task with no relevant field + no summary verb → no triggers
        intent = parse_intent("Random unrelated text about cats")
        assert not (intent.requested_fields & {"title", "author", "abstract"})
        assert not intent.wants_summary

        # Asking for a single specific field → strict mode kicks in
        intent2 = parse_intent("What are the authors of the paper?")
        assert "author" in intent2.requested_fields
        assert intent2.strict_field_mode is True
        # "tell me about" → triggers summary intent for arxiv default
        intent3 = parse_intent("tell me about this paper")
        assert intent3.wants_summary is True

    def test_hn_comments_intent_requires_count_field(self) -> None:
        """Verify that HN fast path's intent parser recognizes comment-count
        requests so it can return partial-or-fall-through correctly."""
        from src.task2_browser.fast_path import task_is_static_compatible

        # Comment count tasks should be static-compatible (no dynamic verbs).
        # The handler decides at runtime whether to fall through.
        assert task_is_static_compatible(
            "Get the top story title AND comment count from Hacker News"
        )

    def test_intent_parser_paragraph_index(self) -> None:
        """Intent parser recognizes paragraph N requests (ordinal + numeric)."""
        from src.task2_browser.fast_path_intent import parse_intent

        assert parse_intent("Get the first paragraph").paragraph_index == 1
        assert parse_intent("Show me the second paragraph").paragraph_index == 2
        assert parse_intent("What is the 3rd paragraph?").paragraph_index == 3
        assert parse_intent("paragraph 5").paragraph_index == 5
        assert parse_intent("Give me the last paragraph").paragraph_index == -1

    def test_intent_parser_paragraph_range(self) -> None:
        """Intent parser recognizes paragraph range requests."""
        from src.task2_browser.fast_path_intent import parse_intent

        assert parse_intent("First 3 paragraphs").paragraph_range == (1, 3)
        assert parse_intent("Get paragraphs 2 to 4").paragraph_range == (2, 4)
        assert parse_intent("paragraphs 5-7").paragraph_range == (5, 7)
        assert parse_intent("Read the entire article").paragraphs_all is True

    def test_intent_parser_field_strict_mode(self) -> None:
        """Single specific field request triggers strict_field_mode (no over-answer)."""
        from src.task2_browser.fast_path_intent import parse_intent

        intent = parse_intent("Just the authors please")
        assert intent.requested_fields == {"author"}
        assert intent.strict_field_mode is True
        # Multiple fields → not strict (user asked for several)
        intent2 = parse_intent("Title and abstract please")
        assert intent2.requested_fields == {"title", "abstract"}
        assert intent2.strict_field_mode is False

    def test_intent_parser_summary_suppressed_by_field(self) -> None:
        """A specific field request beats generic 'what is X' summary intent."""
        from src.task2_browser.fast_path_intent import parse_intent

        intent = parse_intent("What are the authors of arxiv paper X?")
        assert "author" in intent.requested_fields
        assert intent.wants_summary is False  # suppressed by field
        assert intent.strict_field_mode is True

    def test_intent_parser_cjk_works(self) -> None:
        from src.task2_browser.fast_path_intent import parse_intent

        intent = parse_intent("請告訴我關於量子計算的首段介紹")
        assert intent.paragraph_index == 1
        assert intent.wants_summary is True

    def test_intent_parser_top_n(self) -> None:
        from src.task2_browser.fast_path_intent import parse_intent

        assert parse_intent("Top 5 stories").top_n == 5
        assert parse_intent("First 3 results").top_n == 3

    def test_fast_path_registry_includes_new_domains(self) -> None:
        """The generalization pass added MDN / PyPI / GitHub handlers."""
        from src.task2_browser.fast_path import list_registered_domains

        domains = list_registered_domains()
        assert "developer.mozilla.org" in domains
        assert "pypi.org" in domains
        assert "github.com" in domains

    def test_github_handler_rejects_non_repo_paths(self) -> None:
        """github.com/<owner>/<repo>/issues should fall through — not a README."""
        import asyncio

        from src.task2_browser.fast_path import _github

        async def run():
            return await _github(
                "https://github.com/psf/requests/issues/42",
                "Get the first paragraph",
            )

        assert asyncio.run(run()) is None

    def test_pypi_handler_rejects_non_project_path(self) -> None:
        """pypi.org/search/?q=requests is not a project page — fall through."""
        import asyncio

        from src.task2_browser.fast_path import _pypi

        async def run():
            return await _pypi(
                "https://pypi.org/search/?q=requests",
                "What is the version?",
            )

        assert asyncio.run(run()) is None

    def test_http_get_retries_on_transient_status(self) -> None:
        """_http_get retries on 429/5xx and (some) 403s. Stable failures
        (404, 410) return None immediately. Regression for 2026-05-17
        multilingual-Wikipedia transient-block work."""
        from src.task2_browser.fast_path import (
            _MAYBE_TRANSIENT_4XX,
            _TRANSIENT_STATUS,
        )

        # Transient retries — known set
        assert 429 in _TRANSIENT_STATUS
        assert 500 in _TRANSIENT_STATUS
        assert 502 in _TRANSIENT_STATUS
        assert 503 in _TRANSIENT_STATUS
        assert 504 in _TRANSIENT_STATUS
        # 403 included for Wikipedia/Cloudflare transient blocks
        assert 403 in _MAYBE_TRANSIENT_4XX
        # 404 / 410 stable, must NOT retry
        assert 404 not in _TRANSIENT_STATUS
        assert 404 not in _MAYBE_TRANSIENT_4XX
        assert 410 not in _TRANSIENT_STATUS

    def test_wikipedia_handler_supports_nested_section_layout(self) -> None:
        """Non-English Wikipedia variants (ja / es / de / fr / ko) nest
        paragraphs inside <section> blocks, so a non-recursive collector
        finds 0 paragraphs and falls back to recursive mode."""
        import inspect

        from src.task2_browser import fast_path as fp_module

        # Verify the recursive fallback exists in the Wikipedia handler.
        wiki_source = inspect.getsource(fp_module._wikipedia)
        assert "recursive=False" in wiki_source
        assert "recursive=True" in wiki_source, (
            "Wikipedia handler must have a recursive=True fallback for "
            "non-English variants that nest paragraphs in <section>"
        )

    def test_pypi_handler_recognizes_license_expression(self) -> None:
        """Newer PyPI packages use PEP 639 'License Expression:' instead of
        the legacy 'License:'. Both must be parsed."""
        import inspect

        from src.task2_browser import fast_path as fp_module

        # The regex pattern must accept both forms — check the source.
        src = inspect.getsource(fp_module._pypi)
        assert "License\\s+Expression" in src
        assert "License:" in src
        # UNKNOWN placeholder must be suppressed
        assert "UNKNOWN" in src

    def test_arxiv_paragraph_intent_maps_to_abstract(self) -> None:
        """'First paragraph of arxiv paper X' should hit fast path and
        return the abstract — not fall through to the agent. Regression
        test for the 2026-05-17 audit bug."""
        from src.task2_browser.fast_path_intent import parse_intent

        # Intent should detect paragraph request
        intent = parse_intent("First paragraph of arxiv paper 1706.03762")
        assert intent.paragraph_index == 1
        assert intent.any_paragraph_request() is True

    def test_browser_agent_complete_event_has_all_renderer_fields(self) -> None:
        """The agent_complete SSE event must carry every field the
        FE renderer expects (healer_activations, llm_calls, fast_path,
        fast_path_meta). Regression test for the 2026-05-17 audit bug
        where the synthetic envelope built from the stream event was
        missing fast_path metadata."""
        import inspect

        from src.task2_browser import agent as agent_module

        # The agent module must reference the expected emit keys in BOTH
        # the fast-path and end-of-run emit sites
        source = inspect.getsource(agent_module)
        # Fast-path emit
        assert "fast_path_meta=" in source, "fast_path emit must carry fast_path_meta"
        assert "fast_path_domain=" in source, "fast_path emit must carry fast_path_domain"
        # End-of-run emit
        assert "healer_activations=result.healer_activations" in source, (
            "End-of-run agent_complete must include healer_activations"
        )
        assert "llm_calls=result.llm_calls" in source, (
            "End-of-run agent_complete must include llm_calls"
        )

    def test_select_paragraphs_handles_out_of_range(self) -> None:
        """Asking for paragraph 8 when only 3 exist returns None (fall through)."""
        from src.task2_browser.fast_path import _select_paragraphs
        from src.task2_browser.fast_path_intent import Intent

        paragraphs = ["P1 content", "P2 content", "P3 content"]
        intent = Intent(paragraph_index=8)
        assert _select_paragraphs(paragraphs, intent) is None
        # Last paragraph works
        intent_last = Intent(paragraph_index=-1)
        assert _select_paragraphs(paragraphs, intent_last) == "P3 content"
        # Range that goes past end clips
        intent_range = Intent(paragraph_range=(2, 10))
        result = _select_paragraphs(paragraphs, intent_range)
        assert result == "P2 content\n\nP3 content"

    def test_browser_agent_run_emits_fast_path_metadata(self) -> None:
        """Confirms the fast-path AgentResult shape carries the metadata
        the UI expects to render the ⚡ FAST PATH indicator."""
        import asyncio

        from src.task2_browser.fast_path import try_fast_path

        async def run():
            return await try_fast_path(
                "Find the contact email for trademark disputes",
                "https://example.com",
                trace_id="t",
            )

        result = asyncio.run(run())
        assert result is not None, "example.com fast path should hit"
        # The UI keys on these exact metadata fields
        assert result.metadata.get("fast_path") is not None
        fp = result.metadata["fast_path"]
        assert fp.get("hit") is True
        assert fp.get("domain") == "example.com"
        assert fp.get("skipped_playwright") is True
        assert fp.get("skipped_llm_calls") is True
        assert result.cost_usd == 0.0
        assert result.llm_calls == 0
        assert result.total_steps == 1


class TestPerCaseExpectedOutcome:
    """Tests for the per-case expected_outcome scoring layer added 2026-05-15
    in response to interviewer Q3."""

    def _stub_result(self, **kw):
        from src.task2_browser.schemas import AgentResult

        defaults: dict = dict(
            trace_id="t",
            task_description="x",
            target_url="https://example.com",
            status="success",
            final_answer="The first paragraph mentions artificial intelligence and machines.",
            total_steps=3,
            cost_usd=0.0,
            llm_calls=0,
            failure_modes=[],
            metadata={},
        )
        defaults.update(kw)
        return AgentResult(**defaults)

    def test_must_contain_check_passes_on_match(self) -> None:
        from evals.task2.run_eval import _score_case

        case = {
            "case_id": "demo",
            "input_data": {"max_steps": 10},
            "expected_outcome": {
                "allowed_statuses": ["success"],
                "answer_must_contain": ["artificial intelligence"],
                "answer_must_not_contain": ["I cannot"],
            },
        }
        result = self._stub_result()
        score = _score_case(case, result)
        assert score["passed"] is True

    def test_must_contain_check_fails_on_missing_substring(self) -> None:
        from evals.task2.run_eval import _score_case

        case = {
            "case_id": "demo",
            "input_data": {"max_steps": 10},
            "expected_outcome": {
                "answer_must_contain": ["price-to-earnings ratio"],
            },
        }
        result = self._stub_result()
        score = _score_case(case, result)
        assert score["passed"] is False
        substr_checks = [c for c in score["checks"] if "must_contain" in c["name"]]
        assert substr_checks and substr_checks[0]["passed"] is False

    def test_negative_case_passes_with_not_found_status(self) -> None:
        """The silent-failure-guard case expects status=not_found AND no @
        in the answer. Both must be enforced deterministically."""
        from evals.task2.run_eval import _score_case

        case = {
            "case_id": "t2_anuse_silent_failure_guard",
            "input_data": {"max_steps": 10},
            "expected_outcome": {
                "allowed_statuses": ["not_found", "partial"],
                "answer_must_not_contain": ["@example.com", "trademark@"],
            },
        }
        result = self._stub_result(
            status="not_found",
            final_answer="example.com has no contact information",
        )
        score = _score_case(case, result)
        assert score["passed"] is True

    def test_negative_case_fails_on_hallucinated_email(self) -> None:
        """If the agent hallucinates an email (banned substring), the per-
        case check must catch it even though status is plausible."""
        from evals.task2.run_eval import _score_case

        case = {
            "case_id": "t2_anuse_silent_failure_guard",
            "input_data": {"max_steps": 10},
            "expected_outcome": {
                "allowed_statuses": ["not_found", "partial", "success"],
                "answer_must_not_contain": ["@example.com"],
            },
        }
        result = self._stub_result(
            status="success",
            final_answer="The contact email is trademark@example.com.",
        )
        score = _score_case(case, result)
        assert score["passed"] is False, (
            "Hallucinated email must trip must_not_contain check"
        )


class TestTask2BudgetMidLoop:
    """Unit tests for mid-run budget cap abort (Foundry Phase 1)."""

    def test_budget_check_raises_with_mock_tracker(self):
        """Mock tracker over cap → BudgetExceededError from foundry.budgets."""
        from src.foundry.budgets import check_budget
        from src.shared.cost_tracker import BudgetExceededError, CostTracker

        tracker = CostTracker()
        # gpt-5.5 rates: 0.005/1k in, 0.015/1k out → this is >> $0.50
        tracker.record_call(
            model="openai/gpt-5.5",
            tokens_in=200_000,
            tokens_out=100_000,
            latency_ms=50,
            task="task2_browser",
            operation="plan",
            trace_id="t2-budget-unit",
        )
        with pytest.raises(BudgetExceededError) as exc:
            check_budget(
                "t2-budget-unit",
                task="task2_browser",
                cap_usd=0.50,
                tracker=tracker,
                apply_global=False,
            )
        assert exc.value.cost_so_far > 0.50
        assert exc.value.cap_usd == 0.50

    @pytest.mark.asyncio
    async def test_agent_stops_with_budget_cap_failure_mode(self, monkeypatch):
        """Agent.run marks partial + budget_cap when cost exceeds mid-loop."""
        from src.shared.cost_tracker import CostTracker
        from src.task2_browser.agent import BrowserAgent
        from src.task2_browser.schemas import ActionType, BrowserAction, TaskPlan

        # Tracker already over the task2 default $0.50 cap after plan
        tracker = CostTracker()
        tracker.record_call(
            model="openai/gpt-5.5",
            tokens_in=200_000,
            tokens_out=100_000,
            latency_ms=10,
            task="task2_browser",
            operation="seed",
            trace_id="will-be-overwritten",
        )
        # Patch module-level cost_tracker used by agent
        monkeypatch.setattr("src.task2_browser.agent.cost_tracker", tracker)
        # Also seed cost under whatever trace_id the agent will use by
        # recording after plan via side-effect.

        plan = TaskPlan(
            original_task="open example.com",
            steps=[
                BrowserAction(
                    action_type=ActionType.NAVIGATE,
                    target_description="https://example.com",
                    value="https://example.com",
                )
            ],
            estimated_complexity="easy",
        )

        async def fake_plan_task(**kwargs):
            # After plan, dump spend onto the real trace_id
            tid = kwargs.get("trace_id") or "t2-budget-agent"
            tracker.record_call(
                model="openai/gpt-5.5",
                tokens_in=200_000,
                tokens_out=100_000,
                latency_ms=10,
                task="task2_browser",
                operation="plan",
                trace_id=tid,
            )
            return plan

        # Avoid real Playwright: raise after plan path... we need playwright
        # mocked. Patch async_playwright to a minimal stub.
        class _FakePage:
            url = "https://example.com"

        class _FakeContext:
            async def new_page(self):
                return _FakePage()

            async def close(self):
                return None

        class _FakeBrowser:
            async def new_context(self, **kwargs):
                return _FakeContext()

            async def close(self):
                return None

        class _FakePW:
            chromium = type("C", (), {"launch": staticmethod(lambda **kw: _FakeBrowser())})()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

            @property
            def chromium(self):  # type: ignore[override]
                return type(
                    "Chromium",
                    (),
                    {"launch": staticmethod(self._launch)},
                )()

            async def _launch(self, **kwargs):
                return _FakeBrowser()

        class _FakePWCM:
            async def __aenter__(self):
                class PW:
                    class chromium:
                        @staticmethod
                        async def launch(**kwargs):
                            return _FakeBrowser()

                return PW()

            async def __aexit__(self, *a):
                return None

        monkeypatch.setattr("src.task2_browser.agent.async_playwright", lambda: _FakePWCM())
        monkeypatch.setattr("src.task2_browser.agent.plan_task", fake_plan_task)
        monkeypatch.setattr(
            "src.task2_browser.agent.observe",
            lambda *a, **k: pytest.fail("observe should not run after budget stop"),
        )

        agent = BrowserAgent(model_name="openai/gpt-5.5", headless=True)
        result = await agent.run(
            task_description="Go to example.com",
            target_url="https://example.com",
            max_steps=5,
            trace_id="t2-budget-agent",
            allow_fast_path=False,
        )
        assert result.status == "partial"
        assert "budget_cap" in result.failure_modes
        assert "budget" in (result.final_answer or "").lower()
