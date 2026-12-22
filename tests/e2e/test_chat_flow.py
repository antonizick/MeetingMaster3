"""Phase 16b browser checks: Ask AI about this meeting. Open the side panel, ask, follow up, click
a time in the answer and see the player seek, reload and find the chat, clear it; a template
switch while a chat runs; keyboard-only use; "k" typed in the box does not play the recording.
Fake pipeline and the offline fake model; needs Chromium (``MM3_E2E_BROWSER=/usr/bin/chromium``).
With ``MM3_E2E_SCREENSHOTS=<dir>`` it saves ``15-ask-ai-panel.png`` for the docs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e import test_qa_flows as qa
from tests.e2e.test_qa_flows import BLOCKING, _axe, browser_page
from tests.e2e.test_review_flow import shot, written_note
from tests.unit.jobs.helpers import make_tone, requires_ffmpeg

pytestmark = [pytest.mark.e2e, requires_ffmpeg]
pytest.importorskip("playwright.sync_api")

server = qa.server
ANSWERS = "#chat-log .chat-msg.assistant:not(.pending)"


def ask(page: object, question: str, count: int) -> None:
    page.fill("#chat-input", question)  # type: ignore[attr-defined]
    page.press("#chat-input", "Enter")  # type: ignore[attr-defined]
    page.wait_for_function(  # type: ignore[attr-defined]
        "(n) => document.querySelectorAll("
        "'#chat-log .chat-msg.assistant:not(.pending)').length >= n",
        arg=count,
        timeout=30_000,
    )


def test_ask_follow_up_seek_reload_clear(server: tuple[str, Path], tmp_path: Path) -> None:
    base, vault = server
    url = written_note(base, make_tone(tmp_path / "2026-10-11 Chat.m4a", 30.0))
    before = {p: p.read_bytes() for p in vault.rglob("*.md")}
    with browser_page(base, bypass_csp=True) as page:
        page.set_viewport_size({"width": 1500, "height": 950})
        page.goto(url)
        page.wait_for_selector("#preview:not([hidden]) h2")
        assert page.locator("#chat-panel").is_hidden()
        page.click("#btn-chat")
        page.wait_for_selector("#chat-panel:not([hidden])")
        assert page.get_attribute("#btn-chat", "aria-expanded") == "true"
        page.wait_for_selector("#chat-model strong")
        assert "fake-model" in page.inner_text("#chat-model")
        assert page.inner_text("#chat-model .badge") == "local"
        # The note, transcript and player stay usable beside it.
        assert page.locator("#preview").is_visible() and page.locator("#transcript").is_visible()
        assert page.locator("#pl-play").is_visible()

        ask(page, "When does the billing migration land?", 1)
        answer = page.locator(ANSWERS).last
        assert "billing migration" in answer.inner_text()
        stamp = answer.locator(".ts-link").first
        target = float(stamp.get_attribute("data-t") or 0)
        assert target > 1
        stamp.click()
        page.wait_for_function(
            f"Math.abs(document.getElementById('audio').currentTime - {target}) < 0.6"
        )
        page.evaluate("document.getElementById('audio').pause()")

        ask(page, "And the beta build feedback?", 2)
        assert "beta build" in page.locator(ANSWERS).last.inner_text()
        assert page.locator("#chat-log .chat-msg.user").count() == 2
        assert "Answer:" in page.inner_text("#chat-announce")
        shot(page, "15-ask-ai-panel")
        bad = [v for v in _axe(page) if v["impact"] in BLOCKING]
        assert not bad, [v["id"] for v in bad]

        # Reopen the meeting: the conversation is still there.
        page.reload()
        page.wait_for_selector("#preview:not([hidden]) h2")
        page.click("#btn-chat")
        page.wait_for_function("document.querySelectorAll('#chat-log .chat-msg').length === 4")

        # Clear chat asks first, then deletes it.
        page.click("#chat-clear")
        page.click("#chat-confirm-no")
        assert page.locator("#chat-log .chat-msg").count() == 4
        page.click("#chat-clear")
        page.click("#chat-confirm-yes")
        page.wait_for_selector("#chat-status:has-text('Chat cleared.')")
        assert page.locator("#chat-log .chat-msg").count() == 0
        page.reload()
        page.click("#btn-chat")
        page.wait_for_selector("#chat-model strong")
        assert page.locator("#chat-log .chat-msg").count() == 0
    assert {p: p.read_bytes() for p in vault.rglob("*.md")} == before  # no vault file changed


def test_keyboard_only_and_player_keys(server: tuple[str, Path], tmp_path: Path) -> None:
    base, _ = server
    url = written_note(base, make_tone(tmp_path / "2026-10-11 Keys.m4a", 30.0))
    with browser_page(base) as page:
        page.set_viewport_size({"width": 1400, "height": 900})
        page.goto(url)
        page.wait_for_selector("#preview:not([hidden]) h2")
        page.focus("#btn-chat")
        page.keyboard.press("Enter")
        page.wait_for_selector("#chat-panel:not([hidden])")
        assert page.evaluate("document.activeElement.id") == "chat-input"
        page.keyboard.type("k")  # not a player key while typing
        page.wait_for_timeout(200)
        assert page.evaluate("document.getElementById('audio').paused")
        page.keyboard.press("Backspace")
        page.keyboard.type("Any blockers for the general release?")
        page.keyboard.press("Shift+Enter")  # a new line, not a send
        assert page.locator("#chat-log .chat-msg").count() == 0
        page.keyboard.press("Enter")
        page.wait_for_selector(ANSWERS, timeout=30_000)
        page.keyboard.press("Escape")  # closes and gives focus back to the button
        page.wait_for_selector("#chat-panel", state="hidden")
        assert page.evaluate("document.activeElement.id") == "btn-chat"


def test_narrow_window_panel_is_full_width(server: tuple[str, Path], tmp_path: Path) -> None:
    base, _ = server
    url = written_note(base, make_tone(tmp_path / "2026-10-11 Narrow.m4a", 20.0))
    with browser_page(base) as page:
        page.set_viewport_size({"width": 800, "height": 900})
        page.goto(url)
        page.click("#btn-chat")
        page.wait_for_selector("#chat-model strong")
        width = page.evaluate("document.getElementById('chat-panel').getBoundingClientRect().width")
        split = page.evaluate("document.getElementById('ws-split').getBoundingClientRect().width")
        assert width >= split - 2


def test_template_switch_while_a_chat_runs(
    server: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, _ = server
    url = written_note(base, make_tone(tmp_path / "2026-10-11 Both.m4a", 20.0))
    monkeypatch.setenv("MM3_FAKE_LLM_SECONDS", "1.0")
    with browser_page(base) as page:
        page.set_viewport_size({"width": 1500, "height": 950})
        page.goto(url)
        page.wait_for_selector("#preview:not([hidden]) h2")
        page.click("#btn-chat")
        page.wait_for_selector("#chat-model strong")
        page.fill("#chat-input", "What is the launch status?")
        page.press("#chat-input", "Enter")
        page.wait_for_selector("#chat-stop:not([hidden])")
        page.click("#btn-switch")
        page.select_option("#form-switch select[name=template]", "decision-log")
        page.click("#form-switch button[type=submit]")
        page.wait_for_selector("#switch-apply", timeout=60_000)
        page.wait_for_selector(ANSWERS, timeout=30_000)
        assert "launch" in page.locator(ANSWERS).last.inner_text().lower()


def test_stop_puts_the_question_back(
    server: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, _ = server
    url = written_note(base, make_tone(tmp_path / "2026-10-11 Stop.m4a", 20.0))
    monkeypatch.setenv("MM3_FAKE_LLM_SECONDS", "5")
    with browser_page(base) as page:
        page.set_viewport_size({"width": 1500, "height": 950})
        page.goto(url)
        page.click("#btn-chat")
        page.wait_for_selector("#chat-model strong")
        page.fill("#chat-input", "A slow question?")
        page.press("#chat-input", "Enter")
        page.click("#chat-stop")
        page.wait_for_selector("#chat-status:has-text('Stopped')")
        assert page.input_value("#chat-input") == "A slow question?"
        assert page.locator("#chat-log .chat-msg").count() == 0
