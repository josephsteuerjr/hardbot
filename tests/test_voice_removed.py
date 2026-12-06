"""Диктовка убрана из оболочки (06.12.2026, слово владельца): пользоваться ею не будут,
а запись голоса уходила бы с телефона выездника через его мобильный интернет.

Серверная ручка /api/voice осталась, но выключена по умолчанию: пустой VOICE_BACKEND —
это «голоса нет», а не «включим на всякий случай».
"""
from pathlib import Path

import web

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "server" / "miniapp" / "index.html").read_text("utf-8")


def test_voice_off_is_the_default_on_the_server():
    """Пустой VOICE_BACKEND — это «голоса нет», а не «включим на всякий случай»."""
    assert web.VOICE_BACKEND in ("off", *web.VOICE_BACKENDS)
    assert "off" not in web.VOICE_BACKENDS


def test_meta_still_tells_the_shell_whether_speech_exists():
    body = (ROOT / "server" / "web.py").read_text("utf-8")
    assert '"voice": _voice_configured()' in body


def test_no_microphone_button_in_the_card():
    assert 'id="micbtn"' not in SHELL
    assert "toggleVoice" not in SHELL
    assert "Надиктовать" not in SHELL


def test_no_recorder_and_no_speech_request_in_the_shell():
    for piece in ("MediaRecorder", "getUserMedia", "/api/voice", "REC_TIMER", "VOICE_WAIT"):
        assert piece not in SHELL, piece


def test_frozen_style_stays_for_other_frozen_buttons():
    assert ".btn.frozen{opacity:.45;cursor:default}" in SHELL
