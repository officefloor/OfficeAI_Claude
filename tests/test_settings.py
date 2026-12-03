"""Tests keeping the sign in and reading settings."""

from __future__ import annotations

import os
import stat

from officeai_claude.settings import (
    read_api_key,
    read_model,
    sanitize_environment,
    save_api_key,
    save_model,
)


def test_saves_key_readable_only_by_the_person(make_settings, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()

    assert read_api_key(settings) is None
    save_api_key(settings, "sk-ant-test-key")

    assert read_api_key(settings) == "sk-ant-test-key"
    mode = stat.S_IMODE(settings.settings_file.stat().st_mode)
    assert mode == 0o600, oct(mode)


def test_environment_key_wins(make_settings, monkeypatch):
    settings = make_settings()
    save_api_key(settings, "sk-ant-from-file")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-environment")

    assert read_api_key(settings) == "sk-ant-from-environment"


def test_keeps_the_key_and_the_model_together(make_settings, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-test-key")
    save_model(settings, "claude-sonnet-5-5")

    assert read_api_key(settings) == "sk-ant-test-key"
    assert read_model(settings) == "claude-sonnet-5-5"

    save_api_key(settings, "sk-ant-new-key")

    assert read_api_key(settings) == "sk-ant-new-key"
    assert read_model(settings) == "claude-sonnet-5-5"


def test_sanitize_removes_development_sign_in(make_settings, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.com")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "other")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/tmp/other")
    settings = make_settings("account")

    sanitize_environment(settings)

    assert "ANTHROPIC_AUTH_TOKEN" not in os.environ
    assert "ANTHROPIC_BASE_URL" not in os.environ
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert "ANTHROPIC_DEFAULT_OPUS_MODEL" not in os.environ
    assert "CLAUDE_CONFIG_DIR" not in os.environ
