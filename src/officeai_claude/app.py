"""The HTTP interface OfficeAssistant uses to talk to Claude."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from html import escape
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import Auth, verify_api_key
from .events import format_event
from .login import AccountLogin, LoginState
from .redact import register_secret
from .session import AgentFactory, Session
from .settings import AGENT_IMAGE, MODEL_IDS, MODELS, Settings, model_name, read_model, save_api_key, save_model

LOGGER = logging.getLogger(__name__)

INTERFACE_VERSION = "1"

WINDOW_PROGRAM = "/usr/local/bin/officeai-window"

APPLICATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

SIGN_IN_HINTS = {
    "account": "Sign in with your Claude account.",
    "api_key": "Add an Anthropic API key.",
}

STATUS = {
    "interface": INTERFACE_VERSION,
    "provider": "claude",
}


class AppState:
    """Sessions and sign in state of the container."""

    def __init__(self, settings: Settings, agent_factory: AgentFactory | None = None) -> None:
        self.settings = settings
        self.auth = Auth(settings)
        self.login = AccountLogin(settings) if settings.auth_mode == "account" else None
        self.model = read_model(settings) or settings.model
        self.sessions: dict[str, Session] = {}
        self.agent_factory = agent_factory
        self._lock = asyncio.Lock()
        self._windows: set[asyncio.Task[None]] = set()

    def status(self) -> dict[str, Any]:
        """Answers the status endpoint.

        OfficeAssistant shows the agent's name and image. The model is only
        shown when the person opens the AI's setting. OfficeAssistant does not
        open the sign in page, as the AI manages its own sign in.
        """

        models = [dict(model) for model in MODELS]
        if self.model not in MODEL_IDS:
            models.append({"id": self.model, "name": model_name(self.model)})
        return {
            **STATUS,
            "name": self.settings.name,
            "signInHint": SIGN_IN_HINTS.get(self.settings.auth_mode, ""),
            "image": AGENT_IMAGE,
            "model": self.model,
            "modelName": model_name(self.model),
            "models": models,
            "authMode": self.settings.auth_mode,
            "ready": self.auth.is_ready(),
        }

    async def set_model(self, model: str) -> None:
        """Changes the model, for the current sessions and the next ones."""

        if model not in MODEL_IDS:
            raise ValueError("That model is not available")
        self.model = model
        save_model(self.settings, model)
        for session in list(self.sessions.values()):
            await session.set_model(model)

    async def show_sign_in(self) -> None:
        """Starts the sign in.

        For a Claude account, this starts Claude Code's sign in, which opens the
        provider's page in the AI's browser. For an API key, this opens the AI's
        key page. No window opens before this is called.
        """

        if self.login is not None:
            if self.login.is_running():
                await self.login.cancel()
            await self.login.start()
            return
        if self._windows:
            return
        task = asyncio.create_task(self._open_window())
        self._windows.add(task)
        task.add_done_callback(self._windows.discard)

    async def _open_window(self) -> None:
        """Starts the browser window on the AI's xpra display."""

        try:
            process = await asyncio.create_subprocess_exec(
                WINDOW_PROGRAM,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            await process.wait()
        except FileNotFoundError:
            LOGGER.warning("The AI's browser program was not found")
        except Exception as error:
            LOGGER.warning("The AI sign in window could not be opened: %s", type(error).__name__)

    async def create_session(self, application: str) -> Session:
        """Starts a new session."""

        if not APPLICATION.fullmatch(application):
            raise HTTPException(status_code=400)
        if application != "default":
            # This first version works on the first application, default.
            raise HTTPException(status_code=400)
        session = Session(
            session_id=uuid.uuid4().hex,
            application=application,
            settings=replace(self.settings, model=self.model),
            auth=self.auth,
            agent_factory=self.agent_factory,
        )
        await session.start()
        async with self._lock:
            self.sessions[session.id] = session
        return session

    def get_session(self, session_id: str) -> Session | None:
        return self.sessions.get(session_id)

    async def delete_session(self, session_id: str) -> bool:
        """Ends a session, answering whether there was one."""

        async with self._lock:
            session = self.sessions.pop(session_id, None)
        if session is None:
            return False
        await session.delete()
        return True

    async def close(self) -> None:
        """Ends every session, as the container is stopping."""

        async with self._lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for session in sessions:
            try:
                await session.delete()
            except Exception:
                pass
        if self.login is not None:
            await self.login.cancel()


def create_app(settings: Settings | None = None, agent_factory: AgentFactory | None = None) -> FastAPI:
    """Creates the application implementing the agent interface."""

    actual = settings or Settings.from_environment()
    state = AppState(actual, agent_factory)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await state.close()

    app = FastAPI(title="OfficeAssistant Claude", version=INTERFACE_VERSION, lifespan=lifespan)
    app.state.office = state
    app.add_middleware(RefuseWebPages)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> Response:
        if is_api(request.url.path):
            return Response(status_code=error.status_code)
        return JSONResponse({"message": error.detail}, status_code=error.status_code)

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return state.status()

    @app.post("/api/signin")
    async def show_sign_in() -> Response:
        await state.show_sign_in()
        return Response(status_code=202)

    @app.post("/api/model")
    async def set_model(request: Request) -> Response:
        body = await json_body(request)
        model = body.get("model") if isinstance(body, dict) else None
        if not isinstance(model, str) or model not in MODEL_IDS:
            raise HTTPException(status_code=400)
        await state.set_model(model)
        return Response(status_code=202)

    @app.post("/api/sessions")
    async def create_session(request: Request) -> JSONResponse:
        body = await json_body(request)
        application = body.get("application", "default") if isinstance(body, dict) else "default"
        if not isinstance(application, str):
            raise HTTPException(status_code=400)
        session = await state.create_session(application)
        return JSONResponse({"id": session.id}, status_code=201)

    @app.post("/api/sessions/{session_id}/messages")
    async def send_message(session_id: str, request: Request) -> Response:
        session = session_or_404(state, session_id)
        body = await json_body(request)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=400)
        if not state.auth.is_ready():
            raise HTTPException(status_code=409)
        await session.send(text)
        return Response(status_code=202)

    @app.get("/api/sessions/{session_id}/events")
    async def events(session_id: str, request: Request) -> StreamingResponse:
        session = session_or_404(state, session_id)
        last = request.headers.get("last-event-id", "").strip()
        after = int(last) if last.isdigit() else None
        listener, history = session.events.subscribe(after)

        async def stream():
            try:
                for event in history:
                    yield format_event(event)
                while True:
                    try:
                        event = await asyncio.wait_for(listener.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if event is None:
                        return
                    yield format_event(event)
            finally:
                session.events.unsubscribe(listener)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/sessions/{session_id}/answers")
    async def answer(session_id: str, request: Request) -> Response:
        session = session_or_404(state, session_id)
        body = await json_body(request)
        question_id = body.get("id") if isinstance(body, dict) else None
        text = body.get("answer") if isinstance(body, dict) else None
        if not isinstance(question_id, str) or not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=400)
        if not session.questions.answer(question_id, text):
            raise HTTPException(status_code=404)
        return Response(status_code=202)

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> Response:
        if not await state.delete_session(session_id):
            raise HTTPException(status_code=404)
        return Response(status_code=204)

    @app.get("/", response_class=HTMLResponse)
    async def home() -> Response:
        if not state.auth.is_ready():
            return RedirectResponse("/signin", status_code=303)
        return HTMLResponse(connected_page(actual))

    @app.get("/signin", response_class=HTMLResponse)
    async def sign_in(request: Request) -> HTMLResponse:
        change = request.query_params.get("change") == "1"
        if state.auth.is_ready() and not (change and actual.auth_mode == "api_key"):
            return HTMLResponse(connected_page(actual))
        if actual.auth_mode == "account":
            return HTMLResponse(account_page(actual, state.login.state() if state.login else LoginState()))
        return HTMLResponse(api_key_page(actual, request.query_params.get("error")))

    @app.post("/signin/account")
    async def sign_in_account(request: Request) -> Response:
        check_sign_in_origin(request)
        if actual.auth_mode != "account" or state.login is None:
            raise HTTPException(status_code=404, detail="The account sign in is not available.")
        raw = await request.body()
        form = parse_qs(raw.decode("utf-8", "replace"))
        force = (form.get("force") or [""])[0] == "1"
        await state.login.start(force=force)
        return RedirectResponse("/signin", status_code=303)

    @app.post("/signin")
    async def sign_in_key(request: Request) -> Response:
        check_sign_in_origin(request)
        if actual.auth_mode != "api_key":
            raise HTTPException(status_code=404, detail="The API key sign in is not available.")
        raw = await request.body()
        if len(raw) > 10_000:
            return RedirectResponse("/signin?error=missing", status_code=303)
        form = parse_qs(raw.decode("utf-8", "replace"))
        key = (form.get("apiKey") or [""])[0].strip()
        if not key or len(key) > 500:
            return RedirectResponse("/signin?error=missing", status_code=303)
        result = await verify_api_key(key)
        if result != "valid":
            return RedirectResponse(f"/signin?error={result}", status_code=303)
        try:
            save_api_key(actual, key)
        except OSError:
            LOGGER.warning("The API key could not be saved")
            return RedirectResponse("/signin?error=save", status_code=303)
        register_secret(key)
        return RedirectResponse("/signin?done=1", status_code=303)

    return app


def session_or_404(state: AppState, session_id: str) -> Session:
    session = state.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404)
    return session


async def json_body(request: Request) -> Any:
    """Reads a JSON body.

    JSON is required, so another web site the AI's browser visits cannot send a
    form to the API. A cross site JSON request needs a CORS check this server
    never grants.
    """

    raw = await request.body()
    if not raw.strip():
        return {}
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415)
    try:
        return json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=415) from None


def is_api(path: str) -> bool:
    """Whether a path is part of the agent interface."""

    return path == "/api" or path.startswith("/api/")


class RefuseWebPages:
    """Refuses every API request a web page sends.

    OfficeAssistant calls from its server, so sends no Origin header. A page
    the AI's own browser visits always sends one, so cannot drive the AI.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and is_api(scope["path"]):
            if any(name.lower() == b"origin" for name, _ in scope["headers"]):
                await Response(status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def check_sign_in_origin(request: Request) -> None:
    """Rejects a sign in posted by another web site.

    The browser runs pages of this image and of Anthropic. A sign in may come
    from those, or from OfficeAssistant on this computer.
    """

    origin = request.headers.get("origin")
    if not origin:
        return
    host = urlsplit(origin).hostname
    if host not in ("127.0.0.1", "localhost", "officeassistant-ai", "officeassistant"):
        raise HTTPException(status_code=403, detail="The sign in must come from OfficeAssistant.")


def connected_page(settings: Settings) -> str:
    body = f"<p>{escape(settings.name)} is connected.</p><p>You can close this window and return to OfficeAssistant.</p>"
    if settings.auth_mode == "api_key":
        body += '<p><a href="/signin?change=1">Use a different API key</a></p>'
    else:
        body += (
            '<form method="post" action="/signin/account">'
            '<input type="hidden" name="force" value="1">'
            '<button type="submit">Sign in again</button>'
            "</form>"
        )
    return page(f"{settings.name} is connected", body)


def sign_in_button() -> str:
    return '<form method="post" action="/signin/account"><button type="submit">Sign in with Claude</button></form>'


def account_page(settings: Settings, state: LoginState) -> str:
    if state.status == "running":
        body = (
            "<p>A browser window has opened. Sign in with your Claude account there.</p>"
            "<p>This page updates when you are connected.</p>"
        )
        if state.address:
            body += (
                '<p>If the window did not open, <a href="'
                + escape(state.address)
                + '" target="_blank" rel="noreferrer">open the sign in page</a>.</p>'
            )
        return page(f"Connect {settings.name}", body, refresh=True)
    if state.status == "connected":
        return connected_page(settings)
    if state.status == "failed":
        return page(f"Connect {settings.name}", f"<p>{escape(state.message)}</p>{sign_in_button()}")
    body = (
        f"<p>OfficeAssistant uses {escape(settings.name)}, from Anthropic.</p>"
        "<p>Sign in with your Claude account. A browser window opens on your screen for you to sign in.</p>"
        f"{sign_in_button()}"
    )
    return page(f"Connect {settings.name}", body)


def api_key_page(settings: Settings, error: str | None) -> str:
    messages = {
        "invalid": "That key was not accepted. Check the key and try again.",
        "unreachable": "The key could not be checked. Check the internet connection and try again.",
        "missing": "Type the API key.",
        "save": "The key could not be saved. Try again.",
    }
    notice = ""
    if error in messages:
        notice = f'<p class="notice">{messages[error]}</p>'
    body = (
        f"<p>OfficeAssistant uses {escape(settings.name)}, from Anthropic.</p>"
        "<p>Add an Anthropic API key. Create one at "
        '<a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noreferrer">'
        "console.anthropic.com</a>.</p>"
        "<p>The key is kept in your own folder on this computer. It is never shown to the AI.</p>"
        f"{notice}"
        '<form method="post" action="/signin">'
        '<label for="apiKey">API key</label>'
        '<input id="apiKey" name="apiKey" type="password" autocomplete="off" spellcheck="false" required>'
        '<button type="submit">Connect Claude</button>'
        "</form>"
    )
    return page(f"Connect {settings.name}", body)


def page(title: str, body: str, refresh: bool = False) -> str:
    """A plain page, in the AI's own browser."""

    meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{meta}
<title>{escape(title)} · OfficeAssistant</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ font-family: system-ui, sans-serif; line-height: 1.5; margin: 0; }}
main {{ max-width: 38rem; margin: 0 auto; padding: 2.5rem 1.5rem; }}
h1 {{ font-size: 1.6rem; }}
p {{ margin: 0.9rem 0; }}
.notice {{ padding: 0.75rem 1rem; border: 1px solid currentColor; border-radius: 0.5rem; }}
form {{ margin-top: 1.5rem; }}
label {{ display: block; font-weight: 600; margin-bottom: 0.4rem; }}
input {{ box-sizing: border-box; font: inherit; padding: 0.6rem; width: 100%; }}
button {{ font: inherit; margin-top: 1rem; padding: 0.65rem 1.1rem; cursor: pointer; }}
</style>
</head>
<body>
<main>
<h1>{escape(title)}</h1>
{body}
</main>
</body>
</html>
"""
