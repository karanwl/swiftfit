"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { errorText } from "@/components/ui/layout";
import { Button, Slip } from "@/components/ui/primitives";
import { ACCESS, areasFor, levelsFor } from "./assistant-access";

export interface Connection {
  id: string;
  client_name: string;
  connected_at?: string;
  last_used_at?: string;
  permissions: string[];
}

function shortDate(iso?: string): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

/** One connected assistant: who it is, whether it is on, what it may do. */
export function ConnectionRow({ connection, available, onDisconnected, disconnecting }: {
  connection: Connection;
  available: string[];
  onDisconnected: () => void;
  disconnecting: boolean;
}) {
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [selection, setSelection] = useState(connection.permissions);
  const change = useMutation({
    mutationFn: (permissions: string[]) => api(`/api/connect/assistant/connections/${encodeURIComponent(connection.id)}/permissions`, {
      method: "PUT", body: { permissions },
    }),
    onSuccess: () => { setEditing(false); void client.invalidateQueries({ queryKey: ["assistant-connections"] }); },
  });

  const areas = areasFor(available);
  const granted = connection.permissions;
  const paused = granted.length === 0;
  const summary = areas
    .map((area) => ({ area, levels: levelsFor(area, granted) }))
    .filter((item) => item.levels);
  const unchanged = selection.length === granted.length && selection.every((p) => granted.includes(p));
  const toggle = (permission: string) =>
    setSelection((current) => current.includes(permission) ? current.filter((item) => item !== permission) : [...current, permission]);

  return (
    <li className="space-y-4 p-4 sm:p-5">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3">
        <span aria-hidden className="flex size-10 shrink-0 items-center justify-center rounded-full border border-rule bg-field-2 font-display text-section text-ink-2">
          {(connection.client_name.trim()[0] ?? "?").toUpperCase()}
        </span>
        <div className="min-w-0 flex-[1_1_13rem]">
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-body font-medium text-ink">{connection.client_name}</p>
            <span className={`caption rounded-full border px-2 py-0.5 ${paused ? "border-rule text-ink-3" : "border-pass/40 bg-pass/10 text-pass"}`}>
              {paused ? "Paused" : "Active"}
            </span>
          </div>
          <p className="mt-0.5 text-micro text-ink-3">{[
            connection.connected_at && `Connected ${shortDate(connection.connected_at)}`,
            connection.last_used_at ? `last used ${shortDate(connection.last_used_at)}` : "Never used",
          ].filter(Boolean).join(" · ")}</p>
          <p className="mt-1 text-meta text-ink-2">{granted.length === available.length
            ? "Full access" : `${granted.length} of ${available.length} permissions allowed`}</p>
        </div>
        <div className="flex gap-2 max-sm:w-full max-sm:[&>button]:flex-1">
          {!editing && <Button variant="secondary" size="sm" onClick={() => {
            setSelection(connection.permissions); change.reset(); setEditing(true);
          }}>Change access</Button>}
          <Button variant="secondary" size="sm" disabled={disconnecting || change.isPending}
            onClick={onDisconnected}>Disconnect</Button>
        </div>
      </div>

      {editing ? (
        <fieldset className="space-y-3 border-t border-rule pt-4">
          <legend className="caption">What {connection.client_name} may do</legend>
          <div className="border border-rule">
            <div className="grid grid-cols-[1fr_4.5rem_4.5rem] bg-field-2 px-3 py-1.5 text-micro text-ink-3">
              <span>Area</span><span className="text-center">View</span><span className="text-center">Change</span>
            </div>
            {areas.map((area) => (
              <div key={area.id} className="grid grid-cols-[1fr_4.5rem_4.5rem] items-center border-t border-rule px-3 py-2.5">
                <span className="text-meta text-ink">{area.label}</span>
                {([area.read, area.write] as const).map((permission, index) => (
                  <span key={index} className="flex justify-center">
                    {permission ? (
                      <input type="checkbox" className="size-4 accent-(--color-ink)"
                        aria-label={ACCESS[permission] ?? permission}
                        checked={selection.includes(permission)} onChange={() => toggle(permission)} />
                    ) : <span aria-hidden className="text-ink-4">–</span>}
                  </span>
                ))}
              </div>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <Button size="sm" variant="primary" disabled={change.isPending || disconnecting || unchanged}
              onClick={() => change.mutate(selection)}>{change.isPending ? "Saving…" : "Save access"}</Button>
            <Button size="sm" disabled={change.isPending} onClick={() => setEditing(false)}>Cancel</Button>
            <span className="mx-1 hidden h-4 w-px bg-rule sm:block" aria-hidden />
            <Button size="sm" variant="ghost" disabled={change.isPending} onClick={() => setSelection([...available])}>Allow everything</Button>
            <Button size="sm" variant="ghost" disabled={change.isPending} onClick={() => setSelection([])}>Pause all</Button>
          </div>
          <p className="max-w-prose text-micro text-ink-3">Changes apply to existing tokens on the next request. Turn everything off to pause access without disconnecting. Resume download links already shared may remain valid for up to 24 hours.</p>
          {change.error && <Slip>{errorText(change.error, "Could not update this assistant's access.")}</Slip>}
        </fieldset>
      ) : (
        <ul className="flex flex-wrap gap-2" aria-label={`${connection.client_name} access`}>
          {paused ? <li className="text-meta text-ink-3">No actions allowed</li> : summary.map(({ area, levels }) => (
            <li key={area.id} className="rounded-full border border-rule bg-field-2 px-3 py-1 text-micro text-ink-2">
              <span className="font-medium text-ink">{area.label}</span> · {levels}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
