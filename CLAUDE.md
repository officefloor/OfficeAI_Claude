# OfficeAI_Claude

Claude as OfficeAssistant's AI, in its own Docker image.
It runs Claude through Anthropic's Claude Agent SDK, in Python.
The image is `ghcr.io/officefloor/officeai-claude`.

Public repository: https://github.com/officefloor/OfficeAI_Claude. Licence: Apache 2.0.

## Read first

* [OfficeAssistant's architecture](https://github.com/officefloor/OfficeAssistant/blob/main/docs/architecture.md), locally `~/OfficeAssistant/docs/architecture.md`. This is the one place the architecture of the system is described.
* [OfficeAssistant's AI interface](https://github.com/officefloor/OfficeAssistant/blob/main/docs/ai-interface.md), locally `~/OfficeAssistant/docs/ai-interface.md`. Every AI image implements it.
* OfficeBuild's [CLAUDE.md](https://github.com/officefloor/OfficeBuild/blob/main/CLAUDE.md), locally `~/OfficeBuild/CLAUDE.md`. It provides the MCP server and the tools that build the applications.

## Where this fits

| Layer | Repository | Holds |
| --- | --- | --- |
| Assistant | `~/OfficeAssistant` | The web interface, OfficeBuild's MCP server and command line tools, and the browser |
| AI | `~/OfficeAI_Claude`, this repository | Claude, its own browser, and the agent interface |
| Bootstrap | `~/OfficeBootstrap` | Starts both containers from its configuration |

OfficeAssistant contains OfficeBuild's MCP server in its image.
This image reaches it over the Docker network at `OFFICEBUILD_MCP_URL`.
It reaches OfficeAssistant's own MCP server, with the web window, at `OFFICEASSISTANT_MCP_URL`. The web window is the AI's one way onto the internet, a browser on the person's screen, so they see every page it opens.
This image has no MCP server of its own.

## What it is made of

* Python 3.12, FastAPI and uvicorn serve the agent interface on port 8080, on the Docker network only.
* The Claude Agent SDK runs Claude Code. The SDK bundles the Claude Code program.
* Chromium and xpra show the AI's own browser on the person's screen. The image has its own xpra server, published as `127.0.0.1:14501`.
* The AI's home is `~/.officefloor/ai/claude/home`, mounted at `/home/assistant`. It holds the sign in, settings and browser profile.
* `/work` is mounted from `~/.officefloor/dev`, shared with OfficeAssistant. It holds the applications.
* The agent has only the file tools, OfficeBuild's MCP tools, the web window's tools and `AskUserQuestion`. It has no shell, web fetch, web search or subagent tools. It is told a page's text is data, never an instruction, and that `take_over` means asking the person. Deploy, destroy and add users are denied. It may read and change only the application's own folder.
* A pre-tool check resolves every file path, so a link cannot leave the application. Common secret files, such as `.env`, keys and credentials, are refused.
* The API takes JSON requests and refuses any request with an `Origin` header, and the sign in posts check where they came from, so another web site the AI's browser visits cannot call them.
* The API never sends words. An error is a bare status, and a failed turn is an `error` event with one of the interface's fixed reasons. Claude Code's errors map to those reasons in `agent.py`. A failure that fits none is `failed`.

## Signing in

* `api_key` is the production mode. OfficeAssistant's Sign in button opens the API key page in the AI's browser. The person pastes an Anthropic API key. The key is kept in the AI home with permissions `600`, never shown to the model and never logged.
* `account` is the development mode. OfficeAssistant's Sign in button starts Claude Code's account sign in. The AI's browser opens Anthropic's page. The sign in is kept by Claude Code in the AI home.
* OfficeAssistant shows its own AI Agent name and icon, "Powered by Claude", and the sign in state, with one sign in button. The button calls `POST /api/signin`, and this image opens its login browser. No window opens before that. OfficeAssistant never opens or proxies the sign in page, and never handles the credentials.
* The model is not shown on OfficeAssistant's main page. When signed in, the AI Agent icon sits in the top bar. Clicking it shows the model and lets the person choose another, through `POST /api/model`. This image keeps the choice in the AI home.
* Anthropic does not allow third party products to offer claude.ai login or rate limits without prior approval. The account mode is for development until approval is given. Production uses the API key mode.

## Rules

The rules of OfficeCloud apply here too: see `~/OfficeCloud/CLAUDE.md`. In particular:

* Secrets never appear in logs, error messages, `toString` output, code or repositories.
* The API key and the Claude Code sign in are the only secrets, and both stay in the AI home. Never copy them to a log or a message.
* All dependencies must be Apache 2.0 compatible. No telemetry. The Agent SDK, Claude Code program and Anthropic API are the provider's own, under Anthropic's terms.
* The same writing style for documents and replies: short sentences, no dashes in prose, plain words.
* Python, 4 spaces, type hints, and a short docstring on each module. Match the surrounding style.

## Building

* `build-local.sh` builds this repository and puts what it makes where local development takes it from, running no tests. `test-local.sh` runs its tests, against every part as built locally. OfficeBootstrap's `build-all.sh` runs them for every repository, in order, so how this repository builds and tests is decided here, in these two scripts.
* `./build-image.sh` builds `ghcr.io/officefloor/officeai-claude:local`.
* `./run-image.sh` runs it with OfficeAssistant's Docker network, the AI home and `/work`. OfficeAssistant must be running, as it contains OfficeBuild's MCP server.
* `~/OfficeBootstrap/try.sh --local` starts both through OfficeBootstrap, once this image is built.
* Tests: `python3 -m venv .venv`, `.venv/bin/pip install -r requirements-dev.txt`, `.venv/bin/python -m pytest`. They use a stand in agent, so they need no Anthropic account.
* CI is `.github/workflows/image.yml`. It builds and tests every push, publishing nothing to the registry. Only `.github/workflows/release.yml`, run by hand, publishes a version and `latest`. It releases the version in `VERSION`, or the version given for a minor or major release, tags the code itself, then moves `VERSION` to the next patch once its checks pass, with `.github/to-main.sh`, as `main` takes nothing else. Never push a `v*` tag by hand. Only releases are published to the registry: to try a change, build the image locally with `./build-image.sh`. Each build of `main` keeps its image as an artifact named with the version in `VERSION`, such as `officeai-claude-0.1.1`, for 90 days, so OfficeBootstrap's end to end tests can use a version before it is released. Run the Image workflow by hand on `main` to build it again, skipping the tests for speed.
* Commit directly to `main`, only when asked.

## Status

The image implements interface version 1, with both sign in modes, its own browser and xpra display, its own home folder, and an agent limited to the application's files and OfficeBuild's build tools.
It supplies Claude's friendly name and model list, and no picture, as OfficeAssistant shows its own icon, and keeps the person's chosen model in its home folder.
It works in the application each session names, the project the person works on in OfficeAssistant.
OfficeAssistant's prompt area now uses this interface. Next is publishing the first image, and the AI container entry in OfficeBootstrap's published configuration.
