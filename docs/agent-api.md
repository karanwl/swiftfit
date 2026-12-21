# Agent API

SwiftFit's tools over plain HTTP, for agents that don't speak MCP: a Python script, an OpenAI or LangChain agent, n8n, or anything else that can make HTTP requests.

It is the same toolset the MCP connector serves at `/mcp`, with the same names, arguments, permission checks and results. A tool added to the connector shows up here automatically.

## How the work is split

SwiftFit doesn't need an AI key of its own. Your agent is the model:

| Your agent does | SwiftFit does |
| --- | --- |
| Reads the resume into structured form (`save_structured_resume`) | Stores it, keeps one-step undo, reviews it against its readiness rules (`review_base_resume`) |
| Answers each tailoring stage (`start_agent_tailoring` → `submit_agent_tailoring_stage`) | Orders the stages, validates every answer, checks claims against the resume, fits the page |
| Or writes the whole resume under your own instructions (`save_agent_authored_resume`) | Checks format, page limit and page fill; renders PDF and Word |
| Talks to the person | Tracks jobs and application stages |

If SwiftFit also has a provider set up (Settings → AI), the Tailor button in the app uses it. Agents work either way.

## Setup

1. Open SwiftFit → **Settings → AI assistants → API keys** and create a key. Copy it: it is shown once.
2. Everything below uses `http://localhost:8000`. Use the address SwiftFit is running at.

Creating the first key switches SwiftFit to agent mode, unless a provider is already set up.

## Endpoints

| Request | What it returns |
| --- | --- |
| `GET /api/v1` | What this is and where to start |
| `GET /api/v1/instructions` | `{"instructions": "..."}`: the operating instructions to give your model as its system prompt. They tell it to start with `get_account`, never invent resume facts, and how each workflow runs. |
| `GET /api/v1/tools?format=openai` | Tool definitions in OpenAI's function-calling shape (`{"type": "function", "function": {...}}`) |
| `GET /api/v1/tools?format=anthropic` | `{"name", "description", "input_schema"}`, for the Anthropic Messages API |
| `GET /api/v1/tools` | Name, title, description, input schema, and read-only/destructive flags |
| `POST /api/v1/tools/{name}` | Calls a tool. The body is its arguments as JSON (`{}` for none). Needs `Authorization: Bearer <key>`. |

A successful call returns `200` with `{"tool": "<name>", "result": {...}}`. A refused call returns `{"error": "<message>", "tool": "<name>"}`, with these statuses:

- `400`: the tool said no, or an argument is wrong. The message is written to be passed to your model as-is; it says what to do instead.
- `401`: no key, or the key is wrong or revoked.
- `403`: the key's permissions don't include this tool.
- `404`: no such tool.

Listing tools and reading instructions needs no key. Calling a tool does.

## A complete agent loop

This uses the OpenAI Python SDK's chat completions with tools. Any OpenAI-compatible endpoint works, including OpenRouter (which serves Claude, Gemini and others), a local Ollama server, or OpenAI itself.

```python
import json
import os

import httpx
from openai import OpenAI

SWIFTFIT = "http://localhost:8000/api/v1"
KEY = os.environ["SWIFTFIT_API_KEY"]          # from Settings → AI assistants → API keys
llm = OpenAI()                                 # or OpenAI(base_url=..., api_key=...) for another provider
MODEL = os.environ.get("MODEL", "gpt-5")

http = httpx.Client(timeout=180)
instructions = http.get(f"{SWIFTFIT}/instructions").json()["instructions"]
tools = http.get(f"{SWIFTFIT}/tools", params={"format": "openai"}).json()["tools"]


def call_tool(name: str, arguments: dict) -> str:
    response = http.post(
        f"{SWIFTFIT}/tools/{name}",
        json=arguments,
        headers={"Authorization": f"Bearer {KEY}"},
    )
    body = response.json()
    # Results and refusals both go back to the model: a refusal says what to do next.
    return json.dumps(body.get("result", body))


messages = [
    {"role": "system", "content": instructions},
    {"role": "user", "content": input("You: ")},
]
while True:
    reply = llm.chat.completions.create(model=MODEL, messages=messages, tools=tools).choices[0].message
    messages.append(reply)
    if not reply.tool_calls:
        print("Agent:", reply.content)
        messages.append({"role": "user", "content": input("You: ")})
        continue
    for call in reply.tool_calls:
        result = call_tool(call.function.name, json.loads(call.function.arguments or "{}"))
        messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
```

Try it with "Add my resume to SwiftFit" followed by your resume text, then "Save this job and tailor my resume for it" followed by a job posting.

With the Anthropic Messages API, fetch `?format=anthropic` and pass the list as `tools`. Each `tool_use` block's `name` and `input` map straight onto `POST /api/v1/tools/{name}`.

## Plain HTTP

```sh
KEY=sfk_...   # your key

curl -s -X POST http://localhost:8000/api/v1/tools/get_account \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{}'

curl -s -X POST http://localhost:8000/api/v1/tools/save_external_job \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"url": "https://jobs.example.com/123", "title": "Logistics Coordinator",
       "company": "Harbourline Distribution", "job_description": "...the full posting text..."}'
```

## Two ways to tailor

- **SwiftFit's staged process** (`start_agent_tailoring`). Each call returns the current stage's prompt; your agent answers it with `submit_agent_tailoring_stage` until the run completes. SwiftFit validates every answer and sends back anything that breaks a rule. A stage waits about 10 minutes between reads; `extend_agent_tailoring_stage` keeps it open while your agent works, and `get_agent_tailoring_stage` resumes a run from any agent.
- **Your own instructions** (`get_agent_resume_context` → `save_agent_authored_resume`). One call gives your agent the person's resume, the job and the layout; it writes the whole resume and saves it. SwiftFit accepts it if it fits the page limit and fills its last page. If not, nothing is saved and the result's `fit` measurements say how many lines to cut or add. If the last page is short because the person's resume has nothing more to say, resend it with `"allow_sparse": true`. It is saved as it is, with a `page_fill_warning`. Don't pad a resume to avoid this.

Never pass `allow_backend_fallback: true` unless SwiftFit has a provider set up; `get_account` reports `swiftfit_has_ai`.

## Security

SwiftFit listens on `127.0.0.1` only. A key acts as you with the permissions it was created with, so treat it like a password: keep it out of shared code and revoke it in Settings when an agent no longer needs it. Only a hash of each key is stored.
