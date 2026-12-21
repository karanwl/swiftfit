"""The HTTP tool API: SwiftFit's MCP tools for agents that do not speak MCP.

WHY THIS EXISTS. SwiftFit is the system of record and the checker; the model
work can be done by the person's own agent. MCP hosts (Claude, ChatGPT, Cursor,
Codex) connect at `/mcp`. Everything else — a Python script, an OpenAI or
LangChain agent, n8n — connects here, with an API key from Settings:

    GET  /api/v1                 what this is, and where to start
    GET  /api/v1/instructions    the operating instructions to give your model
    GET  /api/v1/tools           every tool with its JSON Schema
                                 (?format=openai | anthropic | mcp)
    POST /api/v1/tools/{name}    call one; the body is the tool's arguments

THE SAME TOOLS, NOT A SECOND API. A call here runs the very tool function the
MCP server registered, through the same permission check, acting as the key's
owner. There is no second copy of any behaviour to drift from the first: a tool
added to the connector appears here, with its schema, automatically.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.db import get_db
from app.models.tables import User
from app.services.integrations import agent_api_keys
from app.services.integrations.assistant_oauth import PERMISSIONS, SCOPE

logger = logging.getLogger(__name__)

keys_router = APIRouter(prefix="/api/settings/api-keys", tags=["settings"])
router = APIRouter(prefix="/api/v1", tags=["agent api"])


# ── Settings: the person's keys ──────────────────────────────────────────────


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    permissions: list[str] | None = Field(default=None, description="Defaults to every permission.")


@keys_router.get("")
def list_api_keys(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return {"keys": agent_api_keys.list_keys(db, user.id), "permissions": list(PERMISSIONS)}


@keys_router.post("")
def create_api_key(payload: ApiKeyCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    try:
        created = agent_api_keys.create_key(db, user.id, payload.name, payload.permissions)
    except agent_api_keys.KeyError_ as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    from app.services import runtime_config

    if runtime_config.adopt_agent_mode(db, updated_by=user.email or ""):
        db.commit()
        runtime_config.reset_cache()
    logger.info("agent_api.key_created user_id=%s key_id=%s", user.id, created["id"])
    return created


@keys_router.delete("/{key_id}")
def revoke_api_key(key_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    try:
        agent_api_keys.revoke_key(db, user.id, key_id)
    except agent_api_keys.KeyError_ as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    logger.info("agent_api.key_revoked user_id=%s key_id=%s", user.id, key_id)
    return {"keys": agent_api_keys.list_keys(db, user.id)}


# ── The tool API ─────────────────────────────────────────────────────────────


def _server(request: Request) -> Any:
    server = getattr(request.app.state, "mcp_server", None)
    if server is None:
        raise HTTPException(status_code=503, detail="The tool API is not available.")
    return server


def _tools(server: Any) -> list[Any]:
    return list(server._tool_manager.list_tools())


def _describe(tool: Any, fmt: str) -> dict[str, Any]:
    description = (tool.description or "").strip()
    schema = tool.parameters or {"type": "object", "properties": {}}
    if fmt == "openai":
        return {"type": "function", "function": {"name": tool.name, "description": description, "parameters": schema}}
    if fmt == "anthropic":
        return {"name": tool.name, "description": description, "input_schema": schema}
    annotations = tool.annotations.model_dump(exclude_none=True) if tool.annotations else {}
    return {
        "name": tool.name,
        "title": tool.title or "",
        "description": description,
        "input_schema": schema,
        "read_only": bool(annotations.get("readOnlyHint")),
        "destructive": bool(annotations.get("destructiveHint")),
    }


@router.get("")
def api_index(request: Request) -> dict:
    base = str(request.base_url).rstrip("/")
    return {
        "name": "SwiftFit tool API",
        "about": (
            "SwiftFit stores the person's resume, jobs and applications, checks and renders resumes, "
            "and orders the tailoring steps. Your agent does the model work by calling these tools."
        ),
        "authentication": "Send 'Authorization: Bearer <key>'. Create a key in SwiftFit: Settings → AI assistants → API keys.",
        "start": [
            f"GET {base}/api/v1/instructions — give these to your model as its operating instructions.",
            f"GET {base}/api/v1/tools?format=openai — tool definitions for function calling (also: anthropic, mcp).",
            f"POST {base}/api/v1/tools/get_account — the first call; its next_step says what is missing.",
        ],
        "mcp": f"{base}/mcp",
        "tool_count": len(_tools(_server(request))),
    }


@router.get("/instructions")
def api_instructions() -> dict:
    from app.api.assistant_mcp import INSTRUCTIONS

    return {"instructions": INSTRUCTIONS}


@router.get("/tools")
def api_tools(request: Request, format: Literal["mcp", "openai", "anthropic"] = "mcp") -> dict:
    return {"format": format, "tools": [_describe(tool, format) for tool in _tools(_server(request))]}


def _authenticated(request: Request, db: Session) -> tuple[User, Any]:
    header = request.headers.get("authorization", "")
    scheme, _, key = header.partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        raise HTTPException(
            status_code=401,
            detail="Send an API key as 'Authorization: Bearer <key>'. Create one in Settings → AI assistants → API keys.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    found = agent_api_keys.authenticate(db, key.strip())
    if found is None:
        raise HTTPException(
            status_code=401, detail="That API key is not valid or was revoked.", headers={"WWW-Authenticate": "Bearer"}
        )
    return found


def _error(status: int, message: str, tool: str) -> JSONResponse:
    return JSONResponse({"error": message, "tool": tool}, status_code=status)


@router.post("/tools/{name}")
async def api_call_tool(
    name: str,
    request: Request,
    arguments: dict[str, Any] | None = Body(default=None),
    db: Session = Depends(get_db),
) -> Any:
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken
    from mcp.server.fastmcp.exceptions import ToolError

    server = _server(request)
    user, key = _authenticated(request, db)
    token = AccessToken(
        token="api-key",
        client_id=f"apikey-{key.id[:12]}",
        scopes=[SCOPE],
        subject=str(user.id),
        claims={
            "email": user.email or "",
            "ver": int(user.token_version or 0),
            "permissions": list(key.permissions or []),
        },
    )
    # The tool's own requests open their own sessions; do not hold this one.
    db.close()
    if server._tool_manager.get_tool(name) is None:
        return _error(404, f"Unknown tool: {name}. GET /api/v1/tools lists them.", name)

    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        result = await server._tool_manager.call_tool(
            name, arguments or {}, context=server.get_context(), convert_result=False
        )
    except ToolError as exc:
        message = str(exc)
        prefix = f"Error executing tool {name}: "
        if message.startswith(prefix):
            message = message[len(prefix):]
        status = 403 if message.startswith("Access to ") else 400
        logger.info("agent_api.tool_refused tool=%s status=%s", name, status)
        return _error(status, message, name)
    finally:
        auth_context_var.reset(reset)

    if isinstance(result, str):
        # The agent-driven tailoring tools answer with compact JSON text.
        try:
            result = json.loads(result)
        except ValueError:
            result = {"text": result}
    logger.info("agent_api.tool_called tool=%s key_id=%s", name, key.id)
    return {"tool": name, "result": result}
