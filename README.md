# OfficeAI_Claude

Claude as OfficeAssistant's AI, in its own Docker image.

Public repository: https://github.com/officefloor/OfficeAI_Claude. Licence: Apache 2.0.

## Why

AI is taking over much of the work junior developers once learned on, so fewer of them get the chance to gain experience.
AI also brings down what custom software costs to build.
OfficeAssistant aims to make custom software affordable for small businesses, a market that could rarely pay for it before.
A bigger market means more work where junior developers can help small businesses with their IT, and gain experience doing it.

## What it is

OfficeAssistant runs as two containers on the person's computer:

* `officeassistant`, from [OfficeAssistant](https://github.com/officefloor/OfficeAssistant), holding the web interface, OfficeBuild's MCP server and the tools that build the applications.
* `officeassistant-ai`, from this repository, holding Claude.

This image implements OfficeAssistant's AI interface, [docs/ai-interface.md](https://github.com/officefloor/OfficeAssistant/blob/main/docs/ai-interface.md). It runs Claude through Anthropic's Claude Agent SDK, in Python. The SDK bundles the Claude Code program the image runs.

The image is `ghcr.io/officefloor/officeai-claude`.

## What Claude may do

* Read and change the application in `/work`.
* Use OfficeBuild's MCP tools to build and check the application.
* Ask the person questions.

It may not deploy or remove an application. Deploying is a button the person presses in OfficeAssistant. The image also leaves out shell commands, web tools and subagents. The container is the sandbox: it sees only its own home folder and `/work`.

A check on every file tool resolves the path first. A link inside the application cannot reach the AI's own home. Files that usually hold secrets, such as `.env`, keys and credentials, are refused. OfficeBuild gives the person its own page for those.

The MCP server is OfficeBuild's, in OfficeAssistant's container. This image has no MCP server of its own.

The application's guide, `AGENTS.md` at its root, is read once as each session starts, and given to Claude with its instructions for the whole session. So it is never read again in it. OfficeAssistant starts a new session for each stage of a change, whose guide differs.

## The person's folders

| Folder on the computer | In the container | Holds |
| --- | --- | --- |
| `~/.officefloor/ai/claude/home` | `/home/assistant` | The sign in, settings and browser profile. Kept when a new image replaces the container |
| `~/.officefloor/dev` | `/work` | The applications, shared with OfficeAssistant |

The AI's home is separate from OfficeAssistant's, so the AI's sign in and settings do not mix with the person's.

## The browser

The image has Chromium and xpra, the same as OfficeAssistant. The person's own screen shows the AI's browser through an xpra client.

| Port | Holds |
| --- | --- |
| `8080` | The AI interface, on the Docker network only. Never published |
| `14500` | xpra inside the image. OfficeBootstrap publishes it as `127.0.0.1:14501` |

The browser profile is in the AI's home folder, so sign ins to Claude and to services survive a new image.

No AI window opens by itself.
OfficeAssistant shows its own AI Agent name and icon, "Powered by Claude", and whether Claude is logged in.
Its single sign in button calls `POST /api/signin`.
This image then opens its login browser: Anthropic's account page, or the API key page.
OfficeAssistant never opens or proxies the sign in page, and never handles the credentials.
When signed in, the AI Agent icon sits in OfficeAssistant's top bar. Clicking it shows the model, and lets the person choose another model.
The choice is kept in Claude's home folder, so it survives a new image.

## Signing in to Claude

There are two modes, chosen with `OFFICEAI_SIGN_IN`.

### API key, for production

OfficeAssistant's single Sign in button opens a plain sign in page in the AI's browser. The person creates an Anthropic API key and pastes it there. The key is kept in the AI's home folder with permissions `600`. It is never shown to the model and never written to a log. Usage is billed to the person's Anthropic account.

This is the production mode. It follows Anthropic's rule for products built on the Agent SDK.

### Claude account, for development

OfficeAssistant's single Sign in button starts Claude Code's account sign in. The AI's browser opens Anthropic's page. The sign in finishes through a local callback inside the container. Claude Code keeps the sign in in the AI's home folder, so it survives a new image.

Anthropic's Agent SDK documentation says third party products may not offer claude.ai login or rate limits without prior approval. This mode is for development now. It can be used in a deployment once Anthropic approves it. OfficeAssistant is free to use and clearly names Anthropic.

## The interface

The image implements interface version 1:

| Endpoint | Does |
| --- | --- |
| `GET /api/status` | Whether Claude is ready, with its name, model list and sign in mode |
| `POST /api/signin` | Starts the sign in in Claude's own browser |
| `POST /api/model` | Changes the model, for new and running sessions |
| `POST /api/sessions` | Starts a session |
| `POST /api/sessions/{id}/messages` | Sends what the person said |
| `GET /api/sessions/{id}/events` | Server sent events: `message`, `tool`, `question`, `done`, `error` |
| `POST /api/sessions/{id}/answers` | Answers a question |
| `DELETE /api/sessions/{id}` | Ends the session |

It works in the application each session names, the project the person works on. OfficeAssistant starts OfficeBuild's MCP server again in that project whenever the person chooses another, and starts a new session.

The API takes JSON requests, and refuses any request with an `Origin` header with `403`. OfficeAssistant calls from its server, so sends none. This stops a web site the AI's browser visits from driving the AI. The sign in pages are the only form posts, and they refuse a post from another web site.

The API sends no words when something fails. An error is a status with no body: `400`, `403`, `404`, `409` when Claude is not signed in, or `415`. A turn that fails sends the `error` event with only a `reason`, such as `signed_out`, `busy` or `failed`. OfficeAssistant chooses every word the person sees. See "When a request fails" in the AI interface.
The connected page offers Use a different API key, or Sign in again for the Claude account, so a stale sign in is not a dead end.

## Settings

| Setting | Meaning |
| --- | --- |
| `OFFICEBUILD_MCP_URL` | OfficeBuild's MCP server, such as `http://officeassistant:7879/mcp` |
| `OFFICEASSISTANT_MCP_URL` | OfficeAssistant's own MCP server, with the web window, such as `http://officeassistant:7880/mcp`. Without it, the AI has no web window |
| `OFFICEASSISTANT_WORK` | The work folder, `/work` |
| `OFFICEASSISTANT_AI_NAME` | The name the person sees, `Claude` |
| `OFFICEAI_SIGN_IN` | `api_key` for production, `account` for development |
| `OFFICEAI_MODEL` | The default model, `claude-opus-5-5` until the person chooses another in OfficeAssistant |
| `OFFICEAI_MODEL_NAME` | Plain name of the default model, when it is not wanted |
| `OFFICEAI_EFFORT` | `low`, `medium`, `high`, `xhigh` or `max`, `high` by default |
| `OFFICEAI_BROWSER` | The program Claude Code opens web pages with |
| `OFFICEAI_LOG_LEVEL` | `INFO` by default |
| `HOME` | The AI's home, `/home/assistant` |

## Building and running locally

Build OfficeAssistant first, as it contains OfficeBuild's MCP server:

```bash
~/OfficeAssistant/build-image.sh
```

Then build this image:

```bash
./build-image.sh
```

OfficeBootstrap starts both from its configuration. For the local images:

```bash
~/OfficeBootstrap/try.sh --local
```

Or run this image directly, with OfficeAssistant already running:

```bash
./run-image.sh
xpra attach tcp://127.0.0.1:14501
```

`./run-image.sh` uses the account sign in for development. Set `OFFICEAI_SIGN_IN=api_key` to try the production path.

## Testing

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests use a stand in agent, so they need no Anthropic account and no model. They cover the interface, the events, the sign in pages and the agent's limits.

## What is in this repository

| Path | Holds |
| --- | --- |
| `src/officeai_claude` | The Python server implementing the interface |
| `tests` | Tests, with a stand in agent |
| `docker/officeai-start` | Starts the server and the xpra server |
| `docker/officeai-browser` | Opens a page in the AI's browser on the xpra display |
| `docker/officeai-window` | Opens the AI's page when the xpra client connects |
| `Dockerfile` | The image, with Chromium and xpra |
| `docs` | The interface is described in OfficeAssistant's repository |
| `.github/workflows/image.yml` | Builds and tests every push and pull request. A build of `main` keeps its image as an artifact, such as `officeai-claude-0.1.1`, for OfficeBootstrap's end to end tests. Run it by hand on `main` to build the artifact again. To try a change on your computer, build the image locally with `./build-image.sh` |
| `.github/workflows/release.yml` | Run by hand. Publishes the version in `VERSION` as that version and `latest`, tags it, and moves `VERSION` to the next patch. Takes a version for a minor or major release |
| `VERSION` | The version in development, which the next release publishes |

## Status

The image implements interface version 1, with Claude through the Agent SDK, OfficeBuild's MCP tools, both sign in modes, its own browser and xpra display, and its own home folder. It supplies Claude's friendly name and model list, and keeps the person's chosen model. The agent is limited to the application's files and OfficeBuild's build tools.

OfficeAssistant's prompt area now uses this interface. Next is publishing the first image and adding it to OfficeBootstrap's published configuration.
