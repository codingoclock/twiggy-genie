"""Runs the pure-JS voice/Hinglish helper tests with Node (skipped if Node is missing)."""

import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node") or (
    "/opt/homebrew/opt/node@22/bin/node"
    if Path("/opt/homebrew/opt/node@22/bin/node").exists()
    else None
)


@pytest.mark.skipif(
    NODE is None, reason="Node is not installed; run tests/js/helpers.test.js by hand"
)
def test_js_helpers() -> None:
    done = subprocess.run(
        [str(NODE), "tests/js/helpers.test.js"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert "helpers ok" in done.stdout


def test_chat_page_loads_the_scripts_and_voice_controls() -> None:
    html = Path("app/web/templates/chat.html").read_text()
    for needle in (
        "helpers.js",
        "chat.js",
        "voice.js",
        'id="mic"',
        "English ya Hinglish dono chalega",
    ):
        assert needle in html
    # helpers must load first: chat.js reads window.GenieHelpers at start-up
    assert html.index("helpers.js") < html.index("chat.js") < html.index("voice.js")


@pytest.mark.skipif(
    NODE is None, reason="Node is not installed; run tests/js/voice.test.js by hand"
)
def test_voice_keeps_listening_through_short_pauses() -> None:
    """Regression: the mic used to stop after 1-2 words (continuous=false ends at a pause)."""
    done = subprocess.run(
        [str(NODE), "tests/js/voice.test.js"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert "voice ok" in done.stdout
