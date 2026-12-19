# AGENTS.md

This repository is the USGS 3DEP LiDAR tile server: it downloads LiDAR point clouds, builds digital surface models (DSMs), and serves web-map tiles.

These rules apply to anyone — human or agent — changing the code.

## Writing for the maintainer

- **Explain GIS jargon.** The maintainer is not a GIS specialist — they come from rock climbing and OpenStreetMap. Spell out acronyms on first use (NAVD88, EPT, CRS, DSM, LAS) and explain the idea in plain language ("the heights are measured from a different zero point", not "mixed vertical datums").
- **Lead with the effect.** Say what a user of the tiles would see before the mechanism behind it.
- **Stay coherent.** Write the conclusion once. Don't narrate abandoned ideas or reverse a decision mid-message; when a finding changes, say what was wrong and what the evidence is now.

## Development environment

- **Entry points.** `process_dsm` takes a sample raster, whereas `generate_tile(grid_method, zoom, x, y)` takes a grid method and tile coordinates.
- **Runs as an AWS Lambda** (`lambda_handler`). Lambda storage is ephemeral, so the `__main__` block and local filesystem paths are for local development only.
- **Production container.** The `Dockerfile` builds from `continuumio/miniconda3` and creates the `lidar` Conda environment from `environment.yml`, which installs `python-pdal=3.2.2` together with its native C++ dependencies when the image is built.
- **Local development / offline tests.** Use the same Conda environment from `environment.yml` (env name `lidar`). Do not install `python-pdal` separately with pip, because it needs native C++ libraries.
- **GitHub CI.** `.github/workflows/tests.yml` runs on pull requests and pushes to `main`. It creates a separate `lidar-test` environment from `environment-test.yml`, runs `python -m pytest -q`, and runs `node --test tests/js/*.test.js`. No linter is configured.
- **Local offline unit tests.** Run these directly on your machine, not in the production container. From the repository root in the `lidar` environment (or the `lidar-test` environment, installing `pytest` from `requirements-dev.txt` if needed), run `python -m pytest -q` and `node --test tests/js/*.test.js`. They need no Docker, AWS credentials, or network access.
- **Manual Docker/Lambda-emulator checks.** To test the production container or the Lambda emulator by hand, follow `LOCAL_TESTING.md`. These checks are not run by CI.

## Before writing code

- **Don't reinvent the wheel.** Check other branches, old PRs and issues, and upstream projects first. If a working implementation exists, port it instead of writing a second, weaker one. Attribute borrowed code and check its license.
- **Read the documentation** for the APIs and formats you touch (PDAL stages, EPT, CloudFront, GIS formats) before implementing.
- **Prefer an existing library** over a custom implementation when it fits; propose it rather than silently adding a dependency.

## Code changes

- **Keep diffs minimal and readable.** Reviewers should see only the changes the task requires. Don't move, rename, reorder, or reformat unrelated code, tests, comments, or documentation. If a move or rename is genuinely needed, do it in its own commit and explain why. Don't mix behavior changes with refactoring or renaming: combining them makes the diff unreadable.
- **Don't rewrite or replace test files wholesale.** Keep existing test names and docstrings; update expectations minimally and append regression cases.
- **Don't delete, reword, or reformat comments, TODOs, or docs that are still accurate.** Comments explain *why* — intent, edge cases, trade-offs — not *what*. If a comment only restates the code, make the code clearer instead. Historical context that explains current behavior is worth keeping.
- **Update all affected documentation** in the same change: README, code comments/docstrings, and any guides the change affects.
- **Verify behavior by running it**, not by reading the diff. When a change is hard to test, say so and give a manual command or example.
- **Don't hand-edit generated artifacts.**

## Commits

- Make every commit a **small, self-contained, working unit** that completes one coherent idea and nothing else. Its tests, documentation, and related configuration belong in the same commit.
- **Fold follow-up fixes into the commit that caused them** (`git rebase -i` with `fixup`) instead of stacking "fix" commits.
- **Write comprehensive messages.** Subject: a concise summary; body: the problem, the chosen approach, and trade-offs. Avoid meta-commentary about the commit process.
- **Use Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `perf:`, `build:`, `chore:`).
- Reference related issues (`Fixes #N`, `Partially addresses #N`).
- **Never commit agent-generated scratch files** (summary notes, chat dumps, session logs).
- The human is author; the agent is co-author (`Co-authored-by:` trailer).

## PRs and issues

- **Open a PR for every change.** Do not merge or close PRs or issues; leave that to the maintainer.
- **Rework an existing PR in place.** Back up the head branch before a force-push.
- **Prefer small, reviewable PRs.** Split unrelated fixes into separate PRs and cross-link related PRs and issues.
- **Don't expand a PR's scope** because a reviewer mentioned an out-of-scope issue; fix that separately.
- PR description: **Background** (what should work), **Problem** (what is wrong), **Visible symptoms**, **What this changes** (scope and non-goals), **Tests**, **Related work**.
- Whenever a PR modifies the way tiles are rendered, try to generate some example tiles showing the Before and After changes and put them in the PR.

## Done checklist

- [ ] Behavior verified (command run, tests, or a clear reason it can't be)
- [ ] Affected docs updated
- [ ] No credentials, secrets, or scratch files in the diff
- [ ] Commits are atomic and their messages explain why
