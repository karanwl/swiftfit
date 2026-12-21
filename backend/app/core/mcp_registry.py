

from __future__ import annotations

from typing import Any

from app.core.config import get_settings


REMOTE_TRANSPORTS = {"http", "sse", "streamable_http"}


def _clean_server(
    server: dict[str, Any], allow_stdio: bool, allow_remote: bool
) -> dict[str, Any] | None:

    transport = str(server.get("transport") or "streamable_http").strip().lower()
    if transport in REMOTE_TRANSPORTS:
        if not allow_remote:
            return None
        url = str(server.get("url") or "").strip()
        # HTTPS ONLY when this is switched on: `headers` and `auth` below are
        # copied through verbatim and are where a credential would sit.
        if not url.startswith("https://"):
            return None
        cleaned: dict[str, Any] = {"transport": transport, "url": url}
        for key in ("headers", "auth", "timeout"):
            if key in server:
                cleaned[key] = server[key]
        return cleaned

    if transport == "stdio" and allow_stdio:
        command = str(server.get("command") or "").strip()
        if not command:
            return None
        cleaned = {"transport": "stdio", "command": command}
        if isinstance(server.get("args"), list):
            cleaned["args"] = server["args"]
        if isinstance(server.get("env"), dict):
            cleaned["env"] = server["env"]
        return cleaned

    return None


def mcp_servers_from_config(config: dict[str, Any] | None) -> dict[str, Any]:

    if not isinstance(config, dict):
        return {}
    servers = config.get("mcpServers") or config.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        return {}

    settings = get_settings()
    allow_stdio = bool(settings.allow_user_stdio_mcp)
    allow_remote = bool(getattr(settings, "allow_user_mcp_servers", False))
    if not (allow_stdio or allow_remote):
        return {}
    cleaned: dict[str, Any] = {}
    for name, server in servers.items():
        if not isinstance(server, dict):
            continue
        safe_name = str(name).strip().replace(" ", "_")
        if not safe_name:
            continue
        cleaned_server = _clean_server(server, allow_stdio, allow_remote)
        if cleaned_server:
            cleaned[safe_name] = cleaned_server
    return cleaned


