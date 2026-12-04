# Fountainhead

A Windows desktop app that lets you and your local programs use ChatGPT, Gemini and Grok through their web chats, as if
they were an API. It drives each site in its own hidden browser. Guest (signed-out) mode works too.

## What it does

- **Chat window.** Talk to ChatGPT, Gemini or Grok from one app, with each site's own chats and models.
- **Tools mode.** The AI works on your PC through a workspace folder. It can read, write and edit files, search, run
  PowerShell, fetch web pages, see and control desktop apps, test pages and programs out of sight, and keep a memory
  per chat. It writes plain-text tool calls in its replies, Fountainhead runs them and sends the results back, until
  the AI sends its final answer.
- **Local API.** Other programs can send prompts and read answers, or use the OpenAI-compatible endpoint.
- **Copies.** Run several independent copies, each with its own ports, sign-ins and data. A copy can run windowless
  with only the AIs it needs, using about 0.8 GB of RAM instead of about 3.5 GB.
- **Recovery.** Usage limits pause a task and resume it in the same chat. A stalled reply is retried, and a frozen page
  is noticed in about 35 seconds and replaced.

## Install

Build the installer (below) and run `dist\FountainheadSetup-<version>.exe`. It installs for your user only, with no
admin rights needed.

## Local API

Every port listens on 127.0.0.1 only. Requests from web pages are refused.

| Port  | What |
|-------|------|
| 51710 | `POST /ask` sends a prompt and returns a job id. `POST /v1/chat/completions` and `GET /v1/models` are OpenAI-compatible (model = `chatgpt`, `gemini` or `grok`). |
| 51711 | `GET /responses?since=SEQ` and `GET /stream` give finished answers and live text. `GET /chats?provider=P` lists a site's chats. |
| 51712 | The app window and its API: jobs, copies, settings, telemetry. |

`GET /api/guide` on any port explains every route with examples. Most routes need the token in
`%USERPROFILE%\.fountainhead\token`, sent as the `X-Fountainhead-Token` header.

```powershell
$t = (Get-Content "$HOME\.fountainhead\token" -Raw).Trim()
Invoke-RestMethod -Method Post http://127.0.0.1:51710/ask -Headers @{"X-Fountainhead-Token"=$t} -ContentType application/json -Body '{"prompt":"hi","chat":"new"}'
Invoke-RestMethod "http://127.0.0.1:51711/responses?since=0&wait=30"
```

Ports and the data folder can be changed with `FOUNTAINHEAD_IN_PORT`, `FOUNTAINHEAD_OUT_PORT`, `FOUNTAINHEAD_UI_PORT`
and `FOUNTAINHEAD_HOME`.

## Build

You need Windows 10 or 11, Python 3.12 (`py`) and, for the installer, [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
.\build.bat
```

This installs the Python packages, builds `dist\Fountainhead.exe` with PyInstaller, then
`dist\FountainheadSetup-<version>.exe`. The version comes from `APP_VERSION` in `fountainhead.py`.

## Tests

```powershell
foreach ($t in "test_openai","test_ports","test_agent","test_peeler","test_loop","test_js","test_audit","test_net") { py "$t.py" }
```

## Files

| File | What |
|------|------|
| `fountainhead.py` | The app: browsers, job queue, ports, tray and window server. |
| `agent.py` | Tools mode: the tool list, parsing tool calls from replies, running them. |
| `net.py` | Reads replies from each site's network stream instead of the drawn page. |
| `desktop.py` | Windows input and reading: keyboard, mouse, UI Automation, OCR. |
| `bench.py` | Tries pages and programs where the user can't see them. |
| `obstacles.py` | Recognizes and clears what a site puts in the way (dialogs, nags, walls). |
| `peeler.py` | Turns Office files, PDFs, notebooks and archives into plain-text pages. |
| `ui.html` | The app window. |
| `installer.iss`, `build.bat`, `stamp.py` | The build and installer. |
