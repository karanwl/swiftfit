# Tailoring modes

## Current design (supersedes the earlier Extended feature set)

**Strict (default for every account).** The full guarded pipeline: job
analysis, positioning plan, writer, polisher, filler, positioning audit,
completion checks (unstated-skill pruning, JD-phrase pruning, source
attribution and copied-JD assertions), page fitting. Always uses the built-in
tailoring rules.

**Extended (switched on by saving your own instructions).** When you save a
tailoring prompt in Settings, the resume is written in ONE call driven by that prompt
(`app/services/resumes/tailoring/stages/extended.py`). No planner, polisher,
filler, audit, fact checks, claim labels or ATS repair run around it. An
Extended account without a saved prompt uses the Strict pipeline.

### Who controls what
- On a local install the person is the operator. Saving a non-empty prompt in
  Settings (or through the connector's `update_user_settings`) records the
  Extended grant; clearing it records Strict (`app/api/settings.py`,
  `_follow_prompt`). The grant is an `AdminSetting` row read by
  `resume_shape.admin_tailoring_mode`; a `tailoring_mode` sent in a saved
  resume shape is ignored.
- Runs freeze both the mode and the active prompt when they are queued, so a
  change only affects runs started afterwards.
- The sample-job preview uses the same Extended prompt builder and current
  page settings, but tests format on a fixture rather than guaranteeing final
  fit.

### What the app still owns in Extended
1. Output format: one JSON object in the resume schema, restructured if
   malformed (`enforce_final_schema`), never rewritten for content.
2. The existing structured editor and resume renderer. In Custom Resume Shape
   mode, the selected enabled sections form a hard allowlist and their saved
   order binds both drafting and final output. The model is told wanted and
   unwanted sections; disabled content is removed from the draft before
   measurement, revisions and storage, not merely hidden in the PDF. An
   enabled section left empty is reported without padding it. In Auto mode the
   prompt may choose sections. Within allowed sections the prompt chooses the
   headline, entries, bullets and claims; saved entry and bullet counts do not
   constrain Extended. The page budget and typography bounds remain binding.
3. Length:
   - The first draft sees only the page limit, full source resume and full job
     description, without an advance line/character quota. This matches the
     agent-authored MCP context's writing freedom; it cannot guarantee matching
     wording because the MCP assistant may use a different model and conversation.
   - After writing, typography absorbs what it can within readable bounds.
     Saved font and spacing settings are guidance, not pins, as in agent-authored
     MCP imports. Strict retains its own typography rules.
   - Residual overflow is measured at the tightest permitted layout
     (`layout_fit.overflow_report`) and sent back to the same prompt with exact
     lines over, characters over, average bullets over, lines per section,
     the longest entries and short last-line bullet tails (the same cues MCP
     imports return). The model decides what to cut. At most 2 revisions; a revision that is not
     shorter is rejected and the next request says so.
   - Still over after that: the run completes with a warning stating the exact
     remaining overflow. Nothing is cut by the app.
   - Under-filled pages are opened up by typography only.

## Unchanged, mode-independent features
- Exact bullet counts (1-7 per role/project) with a wording-only fit pass in
  Strict; in Extended the prompt may choose its own counts.
- User LaTeX templates: validated and stored per user, rendered per run with
  escaped content and the run's fitted layout, compiled in the browser; compile
  errors download nothing; page count reported against the budget.

## Removed
ATS coverage repair, proposed-project generator, claim-tier/interview report,
Extended skill/JD-phrase/attribution relaxations, Extended bold option.

## Not yet verified
- A live Extended run end to end (real model, real prompt, real overflow
  feedback loop) and a real browser compile of a user template (page-count
  marker in the BusyTeX log). Automated tests cover the logic only.
