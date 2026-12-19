# AGENTS.md

Guidance for coding agents (Claude Code, Cursor, Codex and others) working in
this repository. `CLAUDE.md` points here.

## What this is

HA Harness builds throwaway Home Assistant instances with a simulated household
(rooms, people, sensors, faults), runs an integration against them, and scores
what it reports against the known truth. The core is integration-agnostic;
anything specific to one integration is a plugin (the bundled `aod` plugin is
for Area Occupancy Detection). `docs/development.md` has the layout, the rules
the code keeps and how releases work; read it before changing anything.

## Tools: prefer the file tools over the terminal

- **Read** files with the Read tool, not `cat`, `head`, `tail` or `sed -n`.
- **Search** with the Grep and Glob tools where you have them.
- **Change** files with Edit or Write, not `sed -i`, `awk`, `echo >` or
  heredocs. A script is only for a genuinely bulk mechanical change, and say so.
- **Run** things in the terminal: `uv run ...`, `scripts/...`, `git`, `gh`.
- **One plain command per call.** Do not chain with `&&` or `;`, and do not pipe
  through `tail` or `grep` to trim output.
- **Scratch files** (dumps, drafts, throwaway scripts) go in the session's
  scratchpad, never in the repository.

## Commands

```bash
scripts/setup.sh          # environment, hooks
uv run pytest             # the tests
uv run ruff check .       # lint
uv run ruff format .      # format
uv run basedpyright       # type check (findings not in the baseline fail)
scripts/check.sh          # all of the above, a real boot and a build
uv run harness --help
```

Instances live in `instances/` (gitignored). Do not leave instances running
after a test, and destroy the ones you built.

## Rules

- `harness/` never imports a specific integration; that goes in a plugin.
- Everything is a function of the seed and the date: no global random
  generator, wall clock or set iteration order.
- A change to one thing leaves the rest of the history alone.
- Instances listen on loopback only.
- British English in prose and docs.

## Issues before pull requests

Every pull request needs an issue first (see `CONTRIBUTING.md`). For agents:

- **Do not open a pull request for work that has no issue.** Search the open
  issues first; if one fits, work from it and link it (`Closes #N`, or
  `Part of #N` for one step of several).
- **A new feature or behaviour change with no agreed issue: propose it, then
  stop.** Draft a feature-request issue (problem, proposed solution,
  alternatives, open questions) and leave it for the maintainer to discuss.
- **A bug fix:** a bug issue, however short, comes first.
- **Exceptions:** Dependabot updates and the maintainer's release PRs.
- **UI changes** (the terminal UI): screenshots at 1080p in the PR body.
- **One concern and a few hundred changed lines per PR** (tests and lock files
  aside); past about 500, split it. A larger feature is a series of PRs, each
  `Part of #N`, each working on its own. Do not mix in refactors, renames,
  reformatting or dependency bumps. Check the size with
  `git diff --stat origin/next...HEAD` before opening.
- Commit and push only when asked.

## Branches and releases

- `main` holds the current stable release only; `next` is the integration
  branch. Pull requests go to `next` and are squash-merged.
- The Bump workflow commits new Home Assistant pins to `next`.
- A release is `next` merged into `main` with a merge commit (the maintainer's
  release pull request), then the manual Release workflow run on `main`. It
  numbers the release `YEAR.MONTH.PATCH`, tags it, publishes to PyPI and writes
  the notes from the conventional-commit messages since the last tag, so write
  those messages for the reader.
- Never tag or release by hand.
