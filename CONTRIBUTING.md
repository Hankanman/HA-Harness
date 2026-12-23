# Contributing

Contributing should be as easy and transparent as possible, whether it is:

- reporting a bug
- discussing the current state of the code
- submitting a fix
- proposing a new feature

GitHub is used for everything: the code, the issues and the pull requests.

## Start with an issue

**Every pull request needs an issue first.** The code moves quickly, and a pull
request written before the idea is agreed often has to be redone, or conflicts
with work already under way. An issue lets us agree what to build, and how,
before anyone writes code.

- **A new feature or a change in behaviour:** open a
  [feature request](../../issues/new/choose) describing the problem, what you
  would like and any alternatives. Wait until it is discussed and the approach is
  agreed before you start writing code.
- **A bug:** open a [bug report](../../issues/new/choose), even a short one, so
  the fix has a record of what was wrong.
- **Something already has an issue:** search first. If one exists, comment there
  rather than opening another. If its approach is already agreed, work from it.
- **Check open pull requests too.** If your change would touch the same code as
  one, say so in the issue before starting.

The pull request then links its issue (`Closes #123`, or `Part of #123` when it
is one step of several). Dependabot updates and the maintainer's release pull
requests are the only exceptions.

## Keep each pull request small

A pull request should do one thing, small enough to review properly in one
sitting.

- **One concern per pull request.** Do not mix a feature with a refactor, a
  rename, reformatting or a dependency bump. Each is its own pull request.
- **Aim for a few hundred changed lines of code**, not counting tests and lock
  files. Past about 500, split it.
- **Ship a big feature as a series.** Agree the steps in the issue, then open one
  pull request per step, each marked `Part of #123`. Each step should work on its
  own and leave `next` releasable.
- **A fix found along the way** gets its own issue and pull request, rather than
  riding along in an unrelated one.

If something cannot be split, say why in the issue before starting.

## Opening a pull request

1. Fork the repository and create your branch from `next`. Pull requests go to
   `next` and are squash-merged. `main` holds only the current stable release;
   only the maintainer's release pull request, `next` into `main`, targets it.
2. Link the issue the pull request is for.
3. Write the commit messages as conventional commits (`feat:`, `fix:`, `docs:`,
   `chore:`; a `!` before the colon for a breaking change). Release notes are
   written from them (`scripts/release_notes.py`), so write them for the reader.
4. If you changed behaviour, update the documentation in `docs/`.
5. Run `scripts/check.sh` (tests, ruff, basedpyright, a real boot and a build).
6. If it changes anything you can see (the terminal UI), add screenshots at 1080p
   (a 1920×1080 window) to the pull request.

## Setting up

```bash
git clone https://github.com/Hankanman/HA-Harness && cd HA-Harness
scripts/setup.sh
```

`docs/development.md` covers the checks, how the code fits together, the rules
the code keeps, how Home Assistant versions move and how a release is made.

## Style and tests

- [ruff](https://github.com/astral-sh/ruff) formats and lints (`uv run ruff
  format .` and `uv run ruff check . --fix`; the pre-commit hooks run both).
- basedpyright checks `harness/`. Only findings not in
  `.basedpyright/baseline.json` fail; do not add suppressions to hide new ones.
- Tests are grouped by feature (`tests/test_harness_<feature>.py`). A change
  needs a test; none of them start a real Home Assistant.
- British English in prose and documentation.

## Reporting bugs

Report a bug by [opening a new issue](../../issues/new/choose). Good bug reports
have a quick summary, steps to reproduce (be specific, and give the command and
profile if you can), what you expected, what actually happens, and any notes on
why you think it happens.

## Licence

By contributing, you agree that your contributions are licensed under the
project's MIT Licence.
