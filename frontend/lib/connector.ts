"use client";

import { useEffect, useState } from "react";

// WHERE THE ASSISTANT CONNECTOR LIVES, and the ways to hand it to a host. The
// MCP endpoint is served by the same process as this page, so its address is
// this page's own origin: there is no fixed host to write down here.

export const CONNECTOR_NAME = "swiftfit";
const FALLBACK_ORIGIN = "http://localhost:8000";

/** This page's origin, read after mount so the static HTML and the first
 *  client render agree. */
export function useOrigin(): string {
  const [origin, setOrigin] = useState(FALLBACK_ORIGIN);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one read of a browser global after hydration
    setOrigin(window.location.origin);
  }, []);
  return origin;
}

export function connectorUrl(origin: string): string {
  return `${origin.replace(/\/$/, "")}/mcp`;
}

export function connectorDocs(origin: string): string {
  return `${origin.replace(/\/$/, "")}/api/connect/assistant/docs`;
}

/** The `mcpServers` shape most hosts that take a config file accept. */
export function connectorJson(origin: string): string {
  return JSON.stringify({ mcpServers: { [CONNECTOR_NAME]: { type: "http", url: connectorUrl(origin) } } }, null, 2);
}

/** A command-line agent's one-liner. `claude` is the agent that has this form. */
export function connectorCommand(origin: string): string {
  return `claude mcp add --transport http ${CONNECTOR_NAME} ${connectorUrl(origin)}`;
}
