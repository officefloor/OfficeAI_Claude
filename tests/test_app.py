"""Tests the agent interface OfficeAssistant uses."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from officeai_claude.app import create_app
from officeai_claude.settings import read_model, save_api_key
from support import FakeAgent, QuestionAgent, event_stream, next_event


def client(url: str) -> AsyncClient:
    return AsyncClient(base_url=url)


@pytest.mark.anyio
async def test_status_asks_for_sign_in(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            answer = (await http.get("/api/status")).json()
            assert answer["interface"] == "1"
            assert answer["provider"] == "claude"
            assert answer["name"] == "Claude"
            assert answer["signInHint"] == "Add an Anthropic API key."
            assert answer["model"] == "claude-opus-5-5"
            assert answer["modelName"] == "Claude Opus 5.5"
            assert answer["authMode"] == "api_key"
            assert answer["ready"] is False
            assert answer["image"].startswith("data:image/svg+xml;base64,")
            assert any(model["id"] == "claude-sonnet-5-5" for model in answer["models"])
            page = await http.get("/signin")
            assert "API key" in page.text
            assert "console.anthropic.com" in page.text


@pytest.mark.anyio
async def test_sign_in_opens_the_ai_window(make_settings, live_server):
    settings = make_settings()
    app = create_app(settings)
    calls: list[bool] = []

    async def fake_show() -> None:
        calls.append(True)

    app.state.office.show_sign_in = fake_show
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post("/api/signin")
            assert response.status_code == 202
    assert calls == [True]


@pytest.mark.anyio
async def test_changes_the_model(make_settings, live_server):
    settings = make_settings()
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post("/api/model", json={"model": "claude-sonnet-5-5"})
            assert response.status_code == 202
            status = (await http.get("/api/status")).json()
            assert status["model"] == "claude-sonnet-5-5"
            assert status["modelName"] == "Claude Sonnet 5.5"
            invalid = await http.post("/api/model", json={"model": "not-a-model"})
            assert invalid.status_code == 400
    assert read_model(settings) == "claude-sonnet-5-5"


@pytest.mark.anyio
async def test_changes_the_model_of_a_running_agent(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-test-key")
    app = create_app(settings, agent_factory=FakeAgent)
    with live_server(app) as url:
        async with client(url) as http:
            created = await http.post("/api/sessions", json={"application": "default"})
            session_id = created.json()["id"]
            await http.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            stream = event_stream(http, f"/api/sessions/{session_id}/events")
            try:
                await next_event(stream, "done")
            finally:
                await stream.aclose()
            response = await http.post("/api/model", json={"model": "claude-sonnet-5-5"})
            assert response.status_code == 202
            session = app.state.office.sessions[session_id]
            assert session._agent.model == "claude-sonnet-5-5"


@pytest.mark.anyio
async def test_account_sign_in_starts_the_login(make_settings, live_server):
    settings = make_settings("account")
    app = create_app(settings)
    calls: list[bool] = []

    async def fake_start(force: bool = False) -> None:
        calls.append(force)

    app.state.office.login.start = fake_start
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post("/api/signin")
            assert response.status_code == 202
    assert calls == [False]


@pytest.mark.anyio
async def test_sign_in_restarts_a_stuck_login(make_settings):
    settings = make_settings("account")
    app = create_app(settings)
    calls: list = []

    class StuckLogin:
        def is_running(self) -> bool:
            return True

        async def cancel(self) -> None:
            calls.append("cancel")

        async def start(self, force: bool = False) -> None:
            calls.append(("start", force))

    app.state.office.login = StuckLogin()
    await app.state.office.show_sign_in()

    assert calls == ["cancel", ("start", False)]


@pytest.mark.anyio
async def test_signs_in_with_an_api_key(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings)

    async def valid(key: str) -> str:
        assert key == "sk-ant-test-key"
        return "valid"

    monkeypatch.setattr("officeai_claude.app.verify_api_key", valid)
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post(
                "/signin",
                content="apiKey=sk-ant-test-key",
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "origin": "http://127.0.0.1:8080",
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
            assert response.headers["location"] == "/signin?done=1"
            assert (await http.get("/api/status")).json()["ready"] is True
            page = await http.get("/signin?done=1")
            assert "is connected" in page.text


@pytest.mark.anyio
async def test_a_session_answers_with_events(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-test-key")
    app = create_app(settings, agent_factory=FakeAgent)
    with live_server(app) as url:
        async with client(url) as http:
            created = await http.post("/api/sessions", json={"application": "default"})
            assert created.status_code == 201
            session_id = created.json()["id"]

            sent = await http.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            assert sent.status_code == 202

            stream = event_stream(http, f"/api/sessions/{session_id}/events")
            try:
                message = await next_event(stream, "message")
                done = await next_event(stream, "done")
            finally:
                await stream.aclose()
            assert message == {"text": "Echo: hello"}
            assert done == {"text": "Echo: hello"}


@pytest.mark.anyio
async def test_answers_a_question(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-test-key")
    app = create_app(settings, agent_factory=QuestionAgent)
    with live_server(app) as url:
        async with client(url) as http:
            created = await http.post("/api/sessions", json={"application": "default"})
            session_id = created.json()["id"]
            await http.post(f"/api/sessions/{session_id}/messages", json={"text": "ask"})

            stream = event_stream(http, f"/api/sessions/{session_id}/events")
            try:
                question = await next_event(stream, "question")
                assert question["text"] == "Which colour?"
                answered = await http.post(
                    f"/api/sessions/{session_id}/answers",
                    json={"id": question["id"], "answer": "Blue"},
                )
                assert answered.status_code == 202
                message = await next_event(stream, "message")
                done = await next_event(stream, "done")
            finally:
                await stream.aclose()
            assert message == {"text": "You chose Blue."}
            assert done == {"text": "Finished"}


@pytest.mark.anyio
async def test_message_without_sign_in_is_an_error(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings, agent_factory=FakeAgent)
    with live_server(app) as url:
        async with client(url) as http:
            created = await http.post("/api/sessions", json={"application": "default"})
            session_id = created.json()["id"]
            await http.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            stream = event_stream(http, f"/api/sessions/{session_id}/events")
            try:
                error = await next_event(stream, "error")
            finally:
                await stream.aclose()
            assert "not signed in" in error["message"]


@pytest.mark.anyio
async def test_delete_ends_the_session(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-test-key")
    app = create_app(settings, agent_factory=FakeAgent)
    with live_server(app) as url:
        async with client(url) as http:
            created = await http.post("/api/sessions", json={"application": "default"})
            session_id = created.json()["id"]
            deleted = await http.delete(f"/api/sessions/{session_id}")
            assert deleted.status_code == 204

            gone = await http.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            assert gone.status_code == 404
            events = await http.get(f"/api/sessions/{session_id}/events")
            assert events.status_code == 404


@pytest.mark.anyio
async def test_account_sign_in_page(make_settings, live_server):
    settings = make_settings("account")
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            page = await http.get("/signin")
            assert "Claude account" in page.text
            assert "Sign in with Claude" in page.text
            assert (await http.get("/api/status")).json()["ready"] is False


@pytest.mark.anyio
async def test_can_use_a_different_api_key(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    save_api_key(settings, "sk-ant-old-key")
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            page = await http.get("/signin")
            assert "Use a different API key" in page.text
            change = await http.get("/signin?change=1")
            assert 'name="apiKey"' in change.text
            assert "console.anthropic.com" in change.text


@pytest.mark.anyio
async def test_api_requires_json(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post(
                "/api/sessions",
                content='{"application":"default"}',
                headers={"content-type": "text/plain"},
            )
            assert response.status_code == 415


@pytest.mark.anyio
async def test_sign_in_rejects_another_site(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post(
                "/signin",
                content="apiKey=sk-ant-test-key",
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "origin": "https://evil.example",
                },
                follow_redirects=False,
            )
            assert response.status_code == 403
            assert (await http.get("/api/status")).json()["ready"] is False


@pytest.mark.anyio
async def test_account_can_sign_in_again(make_settings, live_server):
    settings = make_settings("account")
    credentials = settings.home / ".claude" / ".credentials.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text("{}", encoding="utf-8")
    app = create_app(settings)

    calls: list[bool] = []

    async def fake_start(force: bool = False) -> None:
        calls.append(force)

    app.state.office.login.start = fake_start
    with live_server(app) as url:
        async with client(url) as http:
            page = await http.get("/signin")
            assert "Sign in again" in page.text
            response = await http.post(
                "/signin/account",
                content="force=1",
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "origin": "http://127.0.0.1:8080",
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
    assert calls == [True]


@pytest.mark.anyio
async def test_other_applications_are_not_yet_available(make_settings, monkeypatch, live_server):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = make_settings()
    app = create_app(settings)
    with live_server(app) as url:
        async with client(url) as http:
            response = await http.post("/api/sessions", json={"application": "other"})
            assert response.status_code == 400
            assert "first application" in response.json()["message"]
