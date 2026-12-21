# SwiftFit

SwiftFit writes a tailored resume for each job you apply to, using only facts from your own resume, and keeps track of your applications. It runs on your own computer.

**SwiftFit is the engine, and the AI is yours.** SwiftFit stores your resume, jobs and applications, orders the tailoring steps, checks every claim against your resume, fits the page, and renders the PDF and Word files. The writing comes from whichever AI you bring:

- **Your AI agent, no key needed.** Claude Code, Claude Desktop, ChatGPT, Cursor or any MCP app connects over MCP. Any other agent or script, such as an OpenAI or LangChain agent or n8n, uses the [HTTP tool API](docs/agent-api.md) with an API key from Settings.
- **Or an AI provider.** Your own key from Anthropic, OpenAI, OpenRouter, DeepSeek, Groq or DeepInfra, or a model on your machine (Ollama, LM Studio). SwiftFit then writes resumes itself from the Tailor button.

Everything stays in one folder on your computer. There's no account and no subscription.

**Download:** [macOS (Apple silicon)](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-mac-arm64.dmg) · [macOS (Intel)](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-mac-intel.dmg) · [Windows](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-Setup.exe) · [Linux](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-x86_64.AppImage)

SPDX-License-Identifier: AGPL-3.0-or-later

## Install

### Desktop app (recommended)

Download the installer for your computer. These links always point at the newest release; older versions are on the [Releases](../../releases) page.

| System | Download |
| --- | --- |
| macOS (Apple silicon: M1 and later) | [SwiftFit-mac-arm64.dmg](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-mac-arm64.dmg) |
| macOS (Intel) | [SwiftFit-mac-intel.dmg](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-mac-intel.dmg) |
| Windows 10 and 11 | [SwiftFit-Setup.exe](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-Setup.exe) |
| Linux (x86-64) | [SwiftFit-x86_64.AppImage](https://github.com/karanwl/swiftfit/releases/latest/download/SwiftFit-x86_64.AppImage) |

Open it. SwiftFit starts, opens in your browser, and puts an icon in your menu bar or system tray. Use that icon to reopen or quit it.

**The first time, your computer may warn you.** Unless a release says it is signed, the installers are not signed with a paid developer certificate, so the operating system asks you to confirm:

- **macOS:** drag SwiftFit into Applications and open it. macOS says it "could not verify SwiftFit is free of malware"; click **Done**. Then open **System Settings → Privacy & Security**, scroll to **Security**, click **Open Anyway** next to "SwiftFit was blocked", and confirm. Open SwiftFit again and choose **Open**. You only do this once.
  If **Open Anyway** does not appear, run `xattr -dr com.apple.quarantine /Applications/SwiftFit.app` in Terminal, then open SwiftFit.
- **Windows:** if SmartScreen appears, click **More info**, then **Run anyway**.
- **Linux:** make the file executable (`chmod +x SwiftFit-*.AppImage`), then run it.

**Updating.** When a new version comes out, SwiftFit shows a notice with a download link. Install the new version over the old one, and your data stays. SwiftFit checks GitHub for releases at most every few hours and sends nothing about you. Turn the check off in **Settings → Updates**, or set `SWIFTFIT_UPDATE_CHECK=0`.

### Docker

```sh
git clone <this repository> swiftfit && cd swiftfit
docker compose up -d
```

Then open <http://localhost:8000>. The port is published on `127.0.0.1` only. Your data is kept in the `swiftfit-data` volume.

### From source

You need [uv](https://docs.astral.sh/uv/) and Node.js 22.

```sh
cd frontend && npm ci && npm run build && cd ..
cd backend && uv run swiftfit
```

## First run

1. **Choose who does the AI work.**
   - **My AI agent:** connect it (see [Connect your AI agent](#connect-your-ai-agent)). Nothing else to set up.
   - **An AI provider:** pick one and paste your API key, or choose **Local model** and give the address of an OpenAI-compatible server such as Ollama (`http://localhost:11434/v1`) or LM Studio (`http://localhost:1234/v1`). Press **Check it works**.
2. **Add your resume.** With a provider, upload or paste it. With an agent, attach it in your agent and say "Add my resume to SwiftFit"; the page moves on when it arrives. Every tailored resume is written from it.
3. **Choose a length.** One page, two pages, or let SwiftFit decide.

Then add jobs on the **Applications** page by pasting a link or the job description, and press **Tailor resume**. With a provider, SwiftFit writes it. With an agent, the button gives you a request to paste into your agent, which names the job. Either way the row shows "Writing" while it works. Download the result as a PDF or a Word file.

A provider costs whatever it charges. A local model costs nothing to run, but small models write noticeably weaker resumes. With your own agent, the writing is part of whatever plan you already pay for.

## Your data

All of it is in one folder:

| System | Folder |
| --- | --- |
| macOS | `~/Library/Application Support/SwiftFit` |
| Windows | `%APPDATA%\SwiftFit` |
| Linux | `~/.local/share/swiftfit` |

It holds `swiftfit.db` (your resume, jobs, applications and tailored resumes), `secrets.env` (the key that encrypts your saved API keys) and `logs/`.

- **Back up:** run `swiftfit backup` (or, from source, `uv run swiftfit backup`). This writes a consistent copy even while SwiftFit is running. Copying the folder while SwiftFit is closed also works.
- **Move to another computer:** copy the folder to the same place on the new computer.
- **Export:** Settings → Your data → **Download my data** gives you a ZIP with a spreadsheet, JSON and every tailored resume.
- **Uninstalling does not delete this folder.** Delete it yourself if you want your data gone.

Keep backups private: they contain your resume and the key that unlocks your saved API keys.

## Connect your AI agent

Every agent gets the same 30 tools: set up the resume, review it with you, save jobs, tailor (either through SwiftFit's checked stages or by writing it under your own instructions), edit, download, and track applications.

**Over MCP** (Claude Code, Claude Desktop, ChatGPT, Cursor, Codex, and other MCP apps). SwiftFit is an MCP server at `http://localhost:8000/mcp`. With Claude Code:

```sh
claude mcp add --transport http swiftfit http://localhost:8000/mcp
```

In other apps, add a custom connector with that address. SwiftFit opens a page in your browser asking you to allow the connection. See [the connector guide](backend/app/api/assistant-connector-guide.txt).

**Over HTTP** (any other agent, script or automation). Create a key in **Settings → AI assistants → API keys**, then:

```sh
curl http://localhost:8000/api/v1/tools?format=openai          # tool definitions for function calling
curl -X POST http://localhost:8000/api/v1/tools/get_account \
  -H "Authorization: Bearer sfk_..." -H "Content-Type: application/json" -d '{}'
```

`format=anthropic` and `format=mcp` work too, and `GET /api/v1/instructions` returns the operating instructions to give your model. See [docs/agent-api.md](docs/agent-api.md) for a complete Python example.

Manage or disconnect agents and keys in Settings → AI assistants. Connecting an agent when no provider is set up switches SwiftFit to agent mode.

## Security

SwiftFit has **no login**. It is safe because it only listens on `127.0.0.1` and refuses requests from other websites and other hostnames. Do not expose it to a network: the app refuses to listen on a non-local address unless you set `SWIFTFIT_ALLOW_REMOTE=true`, and you should only do that behind authentication of your own. See [SECURITY.md](SECURITY.md).

## Configuration

Nothing needs configuring. The optional settings are listed in [.env.example](.env.example).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Releasing:** push a tag such as `v1.2.3`. GitHub Actions writes that version into the app, builds the four installers, starts each one to check it works, and publishes the release only if they all pass. The version is kept in one place, `backend/app/version.py`.

## License

[GNU Affero General Public License v3.0 or later](LICENSE). If you run a modified version of SwiftFit for other people over a network, you must offer them the source code of your version.
