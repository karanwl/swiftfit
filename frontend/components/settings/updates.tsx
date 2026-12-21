"use client";

import { Section, errorText } from "@/components/ui/layout";
import { Slip } from "@/components/ui/primitives";
import { useAppVersion, useSetUpdateCheck } from "@/lib/app-version";

/** The running version, the newest release, and the switch for checking. */
export function UpdateSettings() {
  const { data, error } = useAppVersion();
  const setCheck = useSetUpdateCheck();

  let status: React.ReactNode = "Checking…";
  if (data) {
    if (!data.enabled) status = "Update checks are off.";
    else if (data.update_available)
      status = (
        <>
          SwiftFit <span className="measured">{data.latest}</span> is available.{" "}
          <a href={data.url} target="_blank" rel="noreferrer" className="font-medium underline underline-offset-2">
            Download it
          </a>{" "}
          and install it over this one. Your data stays.
        </>
      );
    else if (data.latest) status = "You have the latest version.";
    else status = "Couldn't reach GitHub just now. SwiftFit will try again later.";
  }

  return (
    <Section
      title="New versions"
      description="SwiftFit checks GitHub for a newer release and tells you when there is one. It sends nothing about you."
    >
      <div className="space-y-2">
        <p className="text-meta text-ink-2">
          You have SwiftFit <span className="measured">{data?.current ?? "…"}</span>. {status}
        </p>
        <label className="flex items-center gap-2 text-meta text-ink-2">
          <input
            type="checkbox"
            className="size-4 accent-(--color-ink)"
            checked={data?.enabled ?? false}
            disabled={!data || data.locked_off || setCheck.isPending}
            onChange={(event) => setCheck.mutate(event.target.checked)}
          />
          Check for new versions
        </label>
        {data?.locked_off && (
          <p className="text-micro text-ink-3">Turned off on this computer with SWIFTFIT_UPDATE_CHECK=0.</p>
        )}
        {(error ?? setCheck.error) != null && <Slip>{errorText(error ?? setCheck.error, "Could not load update settings.")}</Slip>}
      </div>
    </Section>
  );
}
