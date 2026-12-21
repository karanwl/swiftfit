# Security

## The model

SwiftFit is a single-user app with **no login**. Anyone who can send it requests can read your resume and applications, and spend your AI credit. It stays private by only being reachable from your own computer:

- **It listens on `127.0.0.1` only.** The launcher refuses any other address unless `SWIFTFIT_ALLOW_REMOTE=true` is set. The Docker setup publishes the port on `127.0.0.1` only.
- **It answers only to local hostnames.** Requests whose `Host` header is not `localhost`, `127.0.0.1`, `[::1]`, a `*.localhost` name or one listed in `SWIFTFIT_ALLOWED_HOSTS` get a `421`. This blocks DNS-rebinding attacks, where a website points its own hostname at `127.0.0.1` to reach local services.
- **It refuses cross-site writes.** State-changing requests that a browser marks as cross-site (`Sec-Fetch-Site: cross-site`), or that carry a foreign `Origin`, get a `403`. Another website you visit cannot make changes in SwiftFit.
- **The UI is served with a strict policy:** a Content Security Policy that only allows this origin, `X-Frame-Options: DENY`, and `nosniff`.
- **Saved API keys are encrypted at rest** with a key generated on first run and stored in `secrets.env` (mode 600) in your data folder. They are never sent back to the browser.
- **The assistant connector uses OAuth.** An MCP host has to be approved in your browser, and each connection's access can be limited or revoked in Settings.

What leaves your computer: requests to the AI provider you configured (your resume and the job description, to write the tailored resume), fetches of job-posting links you paste, and an update check: a plain request for GitHub's public "latest release" page every few hours, carrying no data about you (turn it off in Settings → Updates or with `SWIFTFIT_UPDATE_CHECK=0`). Nothing else. There is no telemetry.

What this does not protect against: other software or other users on the same computer. Anyone who can run programs as you, or read your data folder, can read your data.

## If you need remote access

Do not set `SWIFTFIT_ALLOW_REMOTE=true` on an open network. Put SwiftFit behind a reverse proxy or VPN that authenticates you, and add the hostname you use to `SWIFTFIT_ALLOWED_HOSTS`.

## Reporting a vulnerability

Please report security problems privately through this repository's GitHub security advisories ("Report a vulnerability" on the Security tab) rather than in a public issue. Include the version, how to reproduce it, and what an attacker gains. You should get an answer within a week.
