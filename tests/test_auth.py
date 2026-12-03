"""Tests the two sign in paths."""

from __future__ import annotations

from officeai_claude.auth import Auth, sign_in_message
from officeai_claude.settings import save_api_key


def test_api_key_path_is_ready_after_the_key_is_saved(make_settings, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings("api_key")
    auth = Auth(settings)

    assert not auth.is_ready()
    save_api_key(settings, "sk-ant-test-key")
    assert auth.is_ready()
    assert auth.agent_environment()["ANTHROPIC_API_KEY"] == "sk-ant-test-key"
    assert "Anthropic API key" in sign_in_message(auth)


def test_account_path_is_ready_after_claude_code_signs_in(make_settings):
    settings = make_settings("account")
    auth = Auth(settings)

    assert not auth.is_ready()
    credentials = settings.home / ".claude" / ".credentials.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text("{}", encoding="utf-8")
    assert auth.is_ready()
    assert "ANTHROPIC_API_KEY" not in auth.agent_environment()
    assert "Claude account" in sign_in_message(auth)
