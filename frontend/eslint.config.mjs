// ESLint flat config.
//
// WHY THIS FILE APPEARED LATE. The `lint` script was `next lint`, which Next 16
// removed. With it gone, `next lint` is parsed as `next <dir>` and the command
// failed with a message about a directory nobody wrote:
//
//     Invalid project directory provided, no such directory: <repo>/lint
//
// It exited 1, so `npm run lint` looked like a lint failure rather than a
// missing tool, and there was no ESLint config in the repo at all — `eslint`
// and `eslint-config-next` were both installed as devDependencies and neither
// had ever been given anything to read. Nothing in CI ran lint, so this was
// invisible: the suite was green and no file had ever been linted.
//
// ESLint 9 wants flat config, and `eslint-config-next` v16 ships one, so this
// is a plain array rather than the old `.eslintrc` `extends`.

import next from "eslint-config-next/core-web-vitals";

const config = [
  {
    // FIRST, AND ALONE IN ITS OWN OBJECT. A flat-config `ignores` key is only
    // global when the object contains nothing else; put it beside `rules` and
    // it silently narrows to that block instead.
    ignores: [
      ".next/**",
      "node_modules/**",
      "next-env.d.ts",
      // Playwright output, regenerated per run.
      "test-results/**",
      "playwright-report/**",
    ],
  },
  ...next,
  {
    // ---------------------------------------------------------------------
    // THE REACT COMPILER RULE FAMILY IS A WARNING HERE, AND THAT IS A CHOICE.
    //
    // The first run of this config reported 67 problems, 65 of them errors,
    // and 62 of those came from four rules that ship with the React-Compiler
    // generation of `eslint-plugin-react-hooks`: `refs`, `set-state-in-effect`,
    // `purity` and `immutability`. They do not flag broken code here. They flag
    // code the compiler cannot safely memoise, which is a different and much
    // weaker claim.
    //
    // What they actually landed on, checked rather than assumed:
    //
    //   * `lib/job-search.ts` (23 of them) — the documented run-id LATCH, a ref
    //     written during render on purpose. It exists because dropping the id
    //     stopped the poll before the reranked results were ever noticed, and
    //     the page needed a manual refresh. It is load-bearing and tested.
    //   * `lib/theme.ts`, `lib/session.tsx` — reading localStorage in an effect
    //     and setting state, which is the ordinary SSR-safe hydration shape.
    //   * `resume-canvas.tsx` — a local counter consumed inside the same render.
    //
    // So the options were: refactor the app's polling and hydration paths as a
    // side effect of repairing a broken npm script (risky, and those paths were
    // hard-won), or silence the rules (hides them), or this — keep every finding
    // visible and printed on every run, but do not fail the build on a class of
    // finding nobody has triaged yet. Burn them down and promote this to
    // "error"; do not delete the block to make the number go away.
    // ---------------------------------------------------------------------
    rules: {
      "react-hooks/refs": "warn",
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/purity": "warn",
      "react-hooks/immutability": "warn",
    },
  },
];

export default config;
