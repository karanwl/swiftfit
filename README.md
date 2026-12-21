# SwiftFit

SwiftFit writes a tailored resume for each job you apply to, using only facts from your own resume, and keeps track of your applications. It runs on your own computer. You bring the AI: your own API key from a provider, or a model running on your machine.

- **Your data stays with you.** Everything is kept in one folder on your computer. Nothing is sent anywhere except the calls to the AI provider you choose.
- **No account and no subscription.** Open it and use it.
- **Works with your AI assistant.** Claude and other assistants can connect to it over MCP to save jobs and tailor resumes from the chat.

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

1. **Choose where the AI runs.** Pick a provider (Anthropic, OpenAI, OpenRouter, DeepSeek, Groq or DeepInfra) and paste your API key, or choose **Local model** and give the address of an OpenAI-compatible server such as Ollama (`http://localhost:11434/v1`) or LM Studio (`http://localhost:1234/v1`). Press **Check it works**.
2. **Add your resume.** Upload it or paste it. Every tailored resume is written from it.
3. **Choose a length.** One page, two pages, or let SwiftFit decide.

Then add jobs on the **Applications** page by pasting a link or the job description, and press **Tailor resume**. Download the result as a PDF or a Word file.

AI calls cost whatever your provider charges. A local model costs nothing to run, but small models write noticeably weaker resumes.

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

## Connect an AI assistant

SwiftFit is an MCP server at `http://localhost:8000/mcp`. With Claude Code:

```sh
claude mcp add --transport http swiftfit http://localhost:8000/mcp
```

Other assistants: add a custom connector with that address. SwiftFit opens a page in your browser asking you to allow the connection. Manage or disconnect assistants in Settings → AI assistants. See [the connector guide](backend/app/api/assistant-connector-guide.txt) for details.

## Security

SwiftFit has **no login**. It is safe because it only listens on `127.0.0.1` and refuses requests from other websites and other hostnames. Do not expose it to a network: the app refuses to listen on a non-local address unless you set `SWIFTFIT_ALLOW_REMOTE=true`, and you should only do that behind authentication of your own. See [SECURITY.md](SECURITY.md).

## Configuration

Nothing needs configuring. The optional settings are listed in [.env.example](.env.example).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## License

[GNU Affero General Public License v3.0 or later](LICENSE). If you run a modified version of SwiftFit for other people over a network, you must offer them the source code of your version.
