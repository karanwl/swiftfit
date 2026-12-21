"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useSession } from "@/lib/session";
import { STEP_COPY, useOnboardingStatus, type StepId } from "@/lib/onboarding";
import { dismissSetupReminder, useSetupReminderDismissed } from "@/lib/setup-nudge";
import { dismissUpdate, useAppVersion, useDismissedUpdate } from "@/lib/app-version";
import type { Route } from "next";
import { Button } from "@/components/ui/primitives";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import {
  CloseIcon,
  DialIcon,
  FiledIcon,
  LeversIcon,
} from "@/components/ui/icons";


type Tab = { href: Route; label: string; Icon: (props: { size?: number; className?: string }) => React.ReactElement };


const GUTTER = "mx-auto w-full max-w-[112rem] px-4 sm:px-6";


export const TABS: Tab[] = [
  { href: "/applications", label: "Applications", Icon: FiledIcon },
  { href: "/settings", label: "Settings", Icon: LeversIcon },
];


export function SetupBanner() {
  const { user } = useSession();
  const { data } = useOnboardingStatus(Boolean(user));
  const userId = user?.id ?? null;
  // Read through an external store rather than component state: the dismissal
  // lives in `localStorage`, which does not exist while the server renders,
  // and a component-state copy would need an effect to catch up. See
  // `lib/setup-nudge`.
  const dismissed = useSetupReminderDismissed(userId);

  if (!data || data.complete) return null;
  // Nothing done at all is the brand-new account, and the only one the root
  // route still walks into the wizard. A band on top of nothing says nothing.
  if (data.completed_count === 0) return null;
  if (dismissed) return null;

  function dismiss() {
    dismissSetupReminder(userId);
  }

  return (
    <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-pen-border bg-pen-soft px-4 py-1.5 text-center text-meta text-pen">
      <span>
        Setup is <span className="measured">{data.completed_count}</span> of{" "}
        <span className="measured">{data.total_steps}</span> done.{" "}
        {STEP_COPY[data.next_step as StepId]?.nav.toLowerCase() ?? "the rest"} is still missing.
      </span>
      {/* PADDING, and not `hit-target hit-auto` — which is what this was, and
          that pair cancels itself out: the utility grows the tappable box with
          a pseudo-element and `hit-auto` deletes the pseudo-element, so the
          only thing it left behind was `position: relative` and a 20px target.
          `hit-auto` is right for a dense register row where the row itself is
          the target; this link is the only control in its band and has no row
          to inherit. `py-1` puts it at 28px, over WCAG 2.2 AA's 24px floor.

          Real padding rather than the 44px pseudo because this band wraps: on
          a narrow phone the sentence and the link are two lines 4px apart, and
          two 44px boxes that far apart overlap. */}
      <Link
        href={`/welcome?step=${data.next_step}` as Route}
        className="inline-block py-1 font-medium underline underline-offset-2"
      >
        Finish setup
      </Link>
      {/* THE WAY OUT. Without this the band was a permanent sentence on every
          page of every visit — the same reminder read on login number one and
          login number ten, which is a complaint rather than a nudge. The
          dismissal is remembered per account (see `lib/setup-nudge`), so the
          reminder is shown once and setup stays reachable from Settings.
          `size-6` is the 24px floor in both directions; the `-my-1` keeps the
          band the height it was, and `hit-target` reaches 44px vertically
          without widening the box into its neighbour. */}
      <button
        type="button"
        onClick={dismiss}
        aria-label="Dismiss the setup reminder"
        title="Dismiss"
        className="hit-target -my-1 -mr-2 flex size-6 shrink-0 items-center justify-center text-pen/70 transition-colors duration-(--duration-fast) ease-(--ease-out-quart) hover:text-pen"
      >
        <CloseIcon size={14} />
      </button>
    </div>
  );
}


export function UpdateBanner() {
  const { data } = useAppVersion();
  const dismissed = useDismissedUpdate();
  if (!data?.update_available || !data.latest || dismissed === data.latest) return null;
  const latest = data.latest;
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-pen-border bg-pen-soft px-4 py-1.5 text-center text-meta text-pen">
      <span>
        SwiftFit <span className="measured">{latest}</span> is available. You have{" "}
        <span className="measured">{data.current}</span>.
      </span>
      <a
        href={data.url}
        target="_blank"
        rel="noreferrer"
        className="inline-block py-1 font-medium underline underline-offset-2"
      >
        Download
      </a>
      <button
        type="button"
        onClick={() => dismissUpdate(latest)}
        aria-label="Dismiss the update notice"
        title="Dismiss"
        className="hit-target -my-1 -mr-2 flex size-6 shrink-0 items-center justify-center text-pen/70 transition-colors duration-(--duration-fast) ease-(--ease-out-quart) hover:text-pen"
      >
        <CloseIcon size={14} />
      </button>
    </div>
  );
}


function NavTabs({ tabs, pathname }: { tabs: Tab[]; pathname: string }) {
  return (
    <>
      {tabs.map((tab) => {
        const active = pathname === tab.href || pathname.startsWith(`${tab.href}/`);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={
              "hit-target hit-auto relative border px-3 py-1.5 text-meta " +
              "whitespace-nowrap transition-colors duration-(--duration-fast) " +
              "ease-(--ease-out-quart) " +
              (active
                ? "border-rule bg-field font-medium text-ink"
                : "border-transparent text-ink-3 hover:bg-field hover:text-ink")
            }
          >
            {active && (
              <span aria-hidden className="absolute inset-x-0 top-0 h-0.5 bg-pen" />
            )}
            {tab.label}
          </Link>
        );
      })}
    </>
  );
}


function BottomNav({ tabs, pathname }: { tabs: Tab[]; pathname: string }) {
  return (
    <nav
      aria-label="Main"
      className="pb-safe fixed inset-x-0 bottom-0 z-30 border-t border-rule bg-field-2/95 backdrop-blur md:hidden"
    >
      <ul className="flex items-stretch">
        {tabs.map((tab) => {
          const active = pathname === tab.href || pathname.startsWith(`${tab.href}/`);
          return (
            <li key={tab.href} className="flex-1">
              <Link
                href={tab.href}
                aria-current={active ? "page" : undefined}
                className={
                  "relative flex h-14 flex-col items-center justify-center gap-1 " +
                  "transition-colors duration-(--duration-fast) ease-(--ease-out-quart) " +
                  (active ? "text-ink" : "text-ink-3 active:bg-field")
                }
              >
                {active && (
                  <span aria-hidden className="absolute inset-x-0 top-0 h-0.5 bg-pen" />
                )}
                <tab.Icon size={20} />
                {/* 10px, tracked out: at this size a caption is read as a label
                    for the mark above it rather than as prose competing with
                    it.

                    `whitespace-nowrap` since the bar went to four columns (five
                    for an admin). Each is `flex-1`, so at 390px five columns are
                    ~78px against ~63px for "Applications" — it fits, but a wrap
                    would push this bar past its own `h-14` and put the labels
                    under the home indicator that `pb-safe` exists to clear. */}
                <span className="whitespace-nowrap text-[0.625rem] leading-none tracking-wide">
                  {tab.label}
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const tabs: Tab[] = TABS;

  return (
    // min-h-dvh, not min-h-screen: on mobile Safari `100vh` includes browser
    // chrome that is not actually there, so a full-height page always
    // overflowed by the height of the toolbar.
    <div className="flex min-h-dvh flex-col">
      {/* Off-screen until focused. Without it, reaching page content by
          keyboard means tabbing through six nav links on every route. */}
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:bg-pen focus:px-3 focus:py-2 focus:text-meta focus:text-field"
      >
        Skip to content
      </a>

      <UpdateBanner />
      <SetupBanner />


      {/* Two rows on a phone, one from `sm:` up.
          The single-row header could not work at 390px and never did: the
          wordmark and the two right-hand controls do not shrink, so `flex-1`
          left the nav about ten pixels wide — a scroll region showing the "J"
          of "Jobs" and nothing else. The app was effectively unnavigable on a
          phone. Giving the nav its own full-width row is the fix; it keeps every
          destination reachable and still scrolls when Admin is present. */}
      <header className="sticky top-0 z-30 border-b border-rule bg-field-2/95 backdrop-blur">
        <div className={`${GUTTER} flex h-topbar items-center gap-3`}>
          <Link
            href={"/applications" as Route}
            className="hit-target hit-auto mr-auto shrink-0 font-display text-section font-semibold tracking-tight md:mr-0"
          >
            SwiftFit
          </Link>

          {/* `items-center`, on a row that is already `items-center`: the nav
              sits on the masthead's line with everything else on it. It used
              to be `items-end self-end` so the active folder tab could reach
              the bottom border — see `NavTabs`. */}
          <nav aria-label="Main" className="hidden flex-1 items-center gap-0.5 md:flex">
            <NavTabs tabs={tabs} pathname={pathname} />
          </nav>
          {/* Sits where the credit balance used to: the masthead's right-hand
              slot is for the two things that are about the session rather than
              the work. */}
          <Link
            href={"/connect" as Route}
            className="hit-target hit-auto hidden text-meta text-ink-3 hover:text-ink md:inline"
          >
            Connect assistant
          </Link>
          <ThemeToggle />
        </div>

      </header>

      {/* A CONSOLE USES THE SCREEN.
          This was `max-w-6xl` — 1152px — which is a reading measure, correct
          for prose and wrong for an instrument panel. On a 1440 or 1920 display
          it threw away a third of the width while the posting-title column
          inside it stayed frozen at 277px and truncated real role names at
          EVERY breakpoint from 360 to 1440. The cap is now wide enough that the
          panel grows with the display; the prose that still needs a measure
          carries `max-w-prose` itself. The cap itself lives in `GUTTER` now,
          shared with the masthead so the two cannot disagree about where the
          page's left edge is. */}
      <main
        id="main"
        // The bottom padding clears the whole docked stack: the nav (3.5rem),
        // the assistant dock resting on top of it on Jobs (~2.8rem), and the
        // home indicator below both. Sized for the TALLEST stack rather than
        // per-route — a page that over-reserves ends in empty stock nobody
        // scrolls to, and a page that under-reserves ends in a row you cannot
        // press.
        //
        // It reserves that room over exactly the range where the bars exist —
        // below `md:`. It used to stop at `sm:` while the assistant dock ran to
        // `xl:`, so from 640 to 1279 the foot of every page was under chrome
        // the page had not been told about.
        // `pt-5`, not `pt-section`. 40px of stock between the masthead and
        // the page was the design's "generous between regions" applied to a
        // seam that is not between two regions — the masthead already closes
        // itself with a rule. On the two pages people open daily it was 40 of
        // the ~400px that stood between them and the first result.
        className={`${GUTTER} flex-1 pt-3 pb-[calc(6.5rem+var(--spacing-section)+env(safe-area-inset-bottom))] md:pb-section`}
      >
        {children}
      </main>

      <BottomNav tabs={tabs} pathname={pathname} />

    </div>
  );
}
