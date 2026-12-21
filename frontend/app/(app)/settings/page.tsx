"use client";

import { useEffect, useState, type ReactNode } from "react";
import { ConnectedAssistantsSettings } from "@/components/settings/connected-assistants";
import { AgentApiKeysSettings } from "@/components/settings/agent-api-keys";
import { AiProviderSettings } from "@/components/settings/ai-provider";
import { ResumeShapeSettings } from "@/components/settings/resume-shape";
import { ResumeCard } from "@/components/settings/resume-card";
import { DataExportSettings } from "@/components/settings/data-export";
import { UpdateSettings } from "@/components/settings/updates";
import { TailoringPromptSettings } from "@/components/settings/tailoring-prompt";
import { Section } from "@/components/ui/layout";
import styles from "./settings.module.css";


const sections = [
  { id: "ai", label: "AI", detail: "Your agent or a provider" },
  { id: "profile", label: "Profile & resume", detail: "Your source information" },
  { id: "tailoring", label: "Tailoring", detail: "How resumes are written" },
  { id: "assistants", label: "AI assistants", detail: "MCP and API keys" },
  { id: "data", label: "Your data", detail: "Download everything" },
  { id: "updates", label: "Updates", detail: "Version and new releases" },
] as const;

const SECTION_IDS = sections.map((section) => section.id);

/** The section nearest the top of the viewport, so the sidebar can say where you are. */
function useActiveSection(ids: readonly string[]): string {
  const [active, setActive] = useState<string>(ids[0] ?? "");
  useEffect(() => {
    if (typeof window === "undefined" || !("IntersectionObserver" in window)) return;
    const elements = ids.map((id) => document.getElementById(id)).filter((el): el is HTMLElement => el !== null);
    if (elements.length === 0) return;
    const ratios = new Map<string, number>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) ratios.set(entry.target.id, entry.isIntersecting ? entry.intersectionRatio : 0);
        const best = [...ratios.entries()].filter(([, ratio]) => ratio > 0).sort((a, b) => b[1] - a[1])[0];
        if (best) setActive(best[0]);
      },
      // A band across the upper-middle of the screen: the section being read,
      // not merely the one whose edge has just appeared.
      { rootMargin: "-15% 0px -55% 0px", threshold: [0, 0.1, 0.25, 0.5, 1] },
    );
    elements.forEach((element) => observer.observe(element));
    return () => observer.disconnect();
  }, [ids]);
  return active;
}

export default function SettingsPage() {
  const active = useActiveSection(SECTION_IDS);
  return (
    <div id="settings-top" className={styles.page}>
      <AccountHead />
      <div className={styles.workspace}>
        <nav className={styles.navigation} aria-label="Settings sections">
          <span className={styles.navTitle}>Your settings</span>
          {sections.map((section) => (
            <a key={section.id} href={`#${section.id}`} aria-current={active === section.id ? "true" : undefined}>
              <span>{section.label}</span>
              <small>{section.detail}</small>
            </a>
          ))}
        </nav>
        <div className={styles.content}>
          <SettingsGroup id="ai" title="AI" description="Your own AI agent does the work, or SwiftFit uses your key.">
            <AiProviderSettings />
          </SettingsGroup>

          <SettingsGroup id="profile" title="Profile & resume" description="The information SwiftFit starts with">
            <Section title="Your resume" description="The record every tailored resume is built from.">
              <ResumeCard />
            </Section>
          </SettingsGroup>

          <SettingsGroup id="tailoring" title="Tailoring" description="Decide how new resumes are prepared">
            <ResumeShapeSettings />
            <TailoringPromptSettings />
          </SettingsGroup>

          <SettingsGroup id="assistants" title="AI assistants" description="Connect Claude, ChatGPT or your own agent over MCP or the API">
            <ConnectedAssistantsSettings />
            <AgentApiKeysSettings />
          </SettingsGroup>

          <SettingsGroup id="data" title="Your data" description="Take your job search with you">
            <DataExportSettings />
          </SettingsGroup>

          <SettingsGroup id="updates" title="Updates" description="Which version you have, and new releases">
            <UpdateSettings />
          </SettingsGroup>
        </div>
      </div>
    </div>
  );
}

function SettingsGroup({ id, title, description, children }: {
  id: string;
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <section id={id} className={styles.group} aria-labelledby={`${id}-heading`}>
      <div className={styles.groupHeading}>
        <div><h2 id={`${id}-heading`}>{title}</h2><p>{description}</p></div>
        <a href="#settings-top" aria-label={`Back to top from ${title}`}>↑ Top</a>
      </div>
      <div className={styles.groupBody}>{children}</div>
    </section>
  );
}


function AccountHead() {
  return (
    <header className={styles.accountHead}>
      <div className={styles.accountIntro}>
        <div className={styles.identity}>
          <h1>Settings</h1>
          <p>Everything is stored on this computer.</p>
        </div>
      </div>
    </header>
  );
}
