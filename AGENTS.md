# AGENTS.md

This repository is the USGS 3DEP LiDAR tile server: it downloads LiDAR point clouds, builds digital surface models (DSMs), and serves web-map tiles.

These rules apply to anyone — human or agent — changing the code.

## Writing for the maintainer

- **Explain GIS jargon.** The maintainer is not a GIS specialist — they come from rock climbing and OpenStreetMap. Spell out acronyms on first use (NAVD88, EPT, CRS, DSM, LAS) and explain the idea in plain language ("the heights are measured from a different zero point", not "mixed vertical datums").
- **Lead with the effect.** Say what a user of the tiles would see before the mechanism behind it.
- **Stay coherent.** Write the conclusion once. Don't narrate abandoned ideas or reverse a decision mid-message; when a finding changes, say what was wrong and what the evidence is now.

## Project orientation

This repo is a Python AWS Lambda service that downloads USGS 3DEP LiDAR point clouds, builds Digital Surface Model (DSM) rasters, and serves 256×256 slippy-map tiles. [README: Architecture](README.md#architecture) is the single source of truth for components and request flow; [README: Development](README.md#development) covers the file layout, and [DEPLOYMENT.md](DEPLOYMENT.md) covers deployment. Update those docs when behavior changes rather than duplicating their detail here.

## Development environment

- **Entry points.** `process_dsm` takes a sample raster, whereas `generate_tile(grid_method, zoom, x, y)` takes a grid method and tile coordinates.
- **Runs as an AWS Lambda** (`lambda_handler`). Lambda storage is ephemeral, so the `__main__` block and local filesystem paths are for local development only.
- **Production container.** The `Dockerfile` builds from `continuumio/miniconda3` and creates the `lidar` Conda environment from `environment.yml`, which installs `python-pdal=3.2.2` together with its native C++ dependencies when the image is built.
- **Local development / offline tests.** Use the same Conda environment from `environment.yml` (env name `lidar`). Do not install `python-pdal` separately with pip, because it needs native C++ libraries.
- **GitHub CI.** `.github/workflows/tests.yml` runs on pull requests and pushes to `main`. It creates a separate `lidar-test` environment from `environment-test.yml`, runs `python -m pytest -q`, and runs `node --test tests/js/*.test.js`. No linter is configured.
- **Local offline unit tests.** Run these directly on your machine, not in the production container. From the repository root in the `lidar` environment (or the `lidar-test` environment, installing `pytest` from `requirements-dev.txt` if needed), run `python -m pytest -q` and `node --test tests/js/*.test.js`. They need no Docker, AWS credentials, or network access.
- **Manual Docker/Lambda-emulator checks.** To test the production container or the Lambda emulator by hand, follow `LOCAL_TESTING.md`. These checks are not run by CI.

## Quick commands

Delete cached test tiles before rerunning `test_multiple_methods.py`. Otherwise it returns the previously saved JPEG from `./<method>/18/77154/98583.jpg` and still prints `Tile saved as ...`, which can look like fresh output. Stop if cache cleanup fails, but allow the test to run when no cached tiles exist. The script also exits 0 when a method prints `❌ No tile data returned`, so inspect the output for every method rather than relying on the exit status. `get_tile_filename` switches the cache to `/tmp` when `AWS_LAMBDA_FUNCTION_NAME` is set, so these commands unset it while running the test.

```bash
# POSIX shell: direct Python test (conda env with GDAL/PDAL, AWS credentials configured)
rm -f ./min/18/77154/98583.jpg ./max/18/77154/98583.jpg ./idw/18/77154/98583.jpg ./mean/18/77154/98583.jpg ./count/18/77154/98583.jpg ./stdev/18/77154/98583.jpg && (unset AWS_LAMBDA_FUNCTION_NAME && SERVER_VERSION=local-test python test_multiple_methods.py)
```

```powershell
# Windows PowerShell: direct Python test (conda env with GDAL/PDAL, AWS credentials configured)
$savedLambdaFunctionName = $env:AWS_LAMBDA_FUNCTION_NAME
$hadServerVersion = Test-Path Env:SERVER_VERSION
$savedServerVersion = $env:SERVER_VERSION
try {
    $cachedTiles = @(
        "./min/18/77154/98583.jpg",
        "./max/18/77154/98583.jpg",
        "./idw/18/77154/98583.jpg",
        "./mean/18/77154/98583.jpg",
        "./count/18/77154/98583.jpg",
        "./stdev/18/77154/98583.jpg"
    ) | Where-Object { Test-Path -Path $_ -ErrorAction Stop }
    if ($cachedTiles) {
        Remove-Item -Path $cachedTiles -ErrorAction Stop
    }
    Remove-Item Env:AWS_LAMBDA_FUNCTION_NAME -ErrorAction SilentlyContinue
    $env:SERVER_VERSION = "local-test"
    python test_multiple_methods.py
} catch {
    Write-Error $_
} finally {
    if ($null -eq $savedLambdaFunctionName) {
        Remove-Item Env:AWS_LAMBDA_FUNCTION_NAME -ErrorAction SilentlyContinue
    } else {
        $env:AWS_LAMBDA_FUNCTION_NAME = $savedLambdaFunctionName
    }
    if ($hadServerVersion) {
        $env:SERVER_VERSION = $savedServerVersion
    } else {
        Remove-Item Env:SERVER_VERSION -ErrorAction SilentlyContinue
    }
}
```

See [LOCAL_TESTING.md](LOCAL_TESTING.md) for Docker/AWS Lambda local-testing procedures, and [README: Quick Start](README.md#quick-start) for full setup. Below are contributor rules; this AGENTS.md is not a replacement for the project docs.

## Before writing code

- **Don't reinvent the wheel.** Check other branches, old PRs and issues, upstream projects, and existing implementations on the web first. If a working implementation exists, port it instead of writing a second, weaker one. Always give attribution and links for anything borrowed, and verify license compatibility.
- **Read the documentation for the APIs, formats, and tools you touch** (or check `--help`/source when documentation is missing) before implementing; don't rely on memory for external contracts. In this repo that includes PDAL stages, EPT, CloudFront, and GIS formats.
- **Prefer an existing library** over a custom implementation when it fits; propose it rather than silently adding a dependency.

## Code changes

- **Match existing conventions exactly.** When changing or adding code, follow the closest existing example as precisely as possible: copy wording, parameter descriptions, section structure, naming, and formatting from the nearest function of the same kind rather than paraphrasing or inventing new phrasing.
- **Keep diffs minimal and readable.** Reviewers should see only the changes the task requires. Don't move, rename, reorder, or reformat unrelated code, tests, comments, or documentation. If a move or rename is genuinely needed, do it in its own commit and explain why. Don't mix behavior changes with refactoring or renaming: combining them makes the diff unreadable, so a refactor is its own PR.

## Testing and verification

- **Don't rewrite or replace test files wholesale.** Keep existing test names and docstrings; update expectations and docstrings minimally when behavior changes, and append regression cases. Delete a test only when its behavior is demonstrably obsolete, and explain the deletion in the commit message.
- **Always write or update tests** when changing code. New functions/methods need tests; bug fixes need regression tests. **Every test function must have a docstring** explaining what behavior it verifies and why.
- **Don't write tautological tests.** Tests should exercise real behavior — the production path, an actual parser/validator, or a built artifact — not merely replace the thing being tested with a stub and assert the stub received the arguments you expected.
- **Don't weaken tests or validation just to make a change pass.** If a test encodes behavior you are intentionally changing (e.g. a characterization test pinning a bug), update or remove it and explain why in the commit message. If it's unclear whether the old behavior is a bug or intended, ask first.
- **Verify changes by running them**, not by reasoning about the diff. Run the relevant test, validator, or command; if it can't be tested automatically, say so and give a manual command or example.

## Comments and documentation

- **Code comments explain *why*** — intent, edge cases, trade-offs — not *what*. If a comment only restates the code, make the code clearer instead. Don't delete, reword, or reformat comments, TODOs, or docs that are still accurate; keep the author's wording while it remains accurate, and avoid wording-only changes. Write comments for any future reader, not the current task: no meta-commentary about the development process (e.g. "fixing my commit according to instructions"), no comments that address the user's prompt, and no added comments on copied code that weren't there originally. Keep process discussions in chat, not in comments or commit messages.
- **Update all affected documentation** in the same PR: README, code comments/docstrings, and any guides the change affects. If the project has translated READMEs, update them too when a change affects the English README.
- **Keep each fact in one home.** Put cross-cutting behavior in reference docs (`README.md`, `DEPLOYMENT.md`, `LOCAL_TESTING.md`), repository process in `AGENTS.md`, and module-private contracts beside the code. Document current shipped behavior; put decision history and rejected alternatives in commit messages, PRs, or notes.
- **Keep setup guides actionable.** Add only steps a person needs to configure or deploy the server. Keep internal state machines, failure-mode explanations, and recovery runbooks in behavior documentation or follow-up issues, and link to them instead of pasting them into setup steps.
- **Keep docs free of process narration.** Remove reasoning transcripts, implementation narration, review history, and duplicated rationale; preserve behavior, failure modes, timing, ownership, exceptions, and consequences the reader needs.

## Hygiene and privacy

- **Don't hand-edit generated artifacts.** Edit the sources they are built from instead.
- **Never commit credentials, secrets, or scratch files** (summary notes, chat dumps, session logs). Credentials come from the environment; never write API keys or tokens into files that are committed, uploaded, or published.
- **Keep private names and personal details out of public artifacts.** Never name private downstream projects or codebases, real names, usernames, machine-specific paths, or internal document/case IDs in public code, tests, docs, commits, PRs, or issues. Describe the requirement generically and scrub private data before publishing. Public contributor identities, copyright/license notices, and attribution links for borrowed work are allowed; the restriction is on private or non-public details.

## Commits

- Make every commit a **small, self-contained, working unit** that completes one coherent idea and nothing else. Its tests, documentation, and related configuration belong in the same commit.
- **Fold follow-up fixes into the commit that caused them** (`git rebase -i` with `fixup`) instead of stacking "fix" commits. History should read as if each commit was correct the first time.
- **Use Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `perf:`, `build:`, `chore:`).
- Reference related issues in commits (`Fixes #N`, `Partially addresses #N`), and cross-link related PRs and issues with `#123` in both directions. When understanding a change, follow those links and treat the linked thread as one context.
- The human is author; the agent is co-author (`Co-authored-by:` trailer).

## Writing commit messages and PR descriptions

Write for someone who has never opened the files, has no access to the conversation that produced the change, and will read this months later. The diff shows *what* changed; the message must supply the model of the system in which the change makes sense.

**Plain writing:** Write plainly and say things once. Use concrete subjects and verbs and short, direct sentences. Every sentence should add a new fact, reason, or instruction; cut filler, throat-clearing, and restatements of the same point. Avoid canned emphasis, rule-of-three lists, "not just X but Y" constructions, boilerplate summaries, unexplained jargon, and stale dates.

1. **Lead with the change.** One sentence: what changed and where. Then explain it properly.
2. **State the old behaviour as a spec.** What did the code assume, and what actually happens at runtime? Do not assume the reader can reconstruct it from function names or from the new code.
3. **Describe mechanisms, not verdicts.** Replace "flaky", "racy", "wrong" and "broken" with the sequence of events that produces the failure, quoting real input and output where possible. A label says something is bad; a mechanism says why.
4. **Explain how the old behaviour could look fine.** Where a false positive is possible, say what the passing case was actually measuring. That is usually the central insight, and it is the part a future reader cannot recover from the diff.
5. **Make the causal chain explicit and ordered.** Because A, B had no value; because B was absent, C could only guess. Use concrete nouns instead of "this" or "it" when the referent was a sentence or two back.
6. **Separate what changed from what deliberately did not.** Name the non-goal, and say where displaced responsibility or coverage now lives ("we no longer check X here; X is covered in Y"), so the next reader does not assume a gap.
7. **Keep it self-contained.** Describe the problem in words before citing issue or PR numbers, define terms on first use, and do not rely on the reader having followed the history. Links are supporting evidence, never the explanation: if understanding the change requires opening another issue or PR, the message is incomplete.
8. **Use prose for reasoning, bullets for parallel facts.** Complete sentences, one idea each. Length is not the constraint; clarity is. Chopping prose into Simple English does not make it clearer.

If you had to ask questions to understand your own change, those questions and their answers belong in the message.

Use these PR section headings: **Background** (what should work), **Problem** (what is wrong), **Visible symptoms**, **What this changes** (scope and non-goals), **Why you might not want to merge this**, **Tests**, **Related work** (when stacked PRs or merge order matter). The description should stand alone for a reviewer who has not read the issue or agent chat.

**Template:**

```
<one sentence: what changed, and where>
<background: how the thing behaves today, in terms a newcomer can follow>
<problem: the concrete failure, with real evidence, and why it could look fine>
<change: what now happens, what deliberately does not, and where that moved>
```

## PRs and issues

- **Update the PR description whenever code changes.** Whenever an agent changes code in a pull request, it must update that PR's description in a separate edit so the description matches the actual diff; a Git push does not update the description. Any change to what the PR does updates the description, not only the first push; cover the summary, the what-changed list, the tests section, and any claim that there is no behavior change. If the scope of the change shrank during review, the description says what is actually in the diff now, and what was dropped. A PR description that contradicts the code is a bug, the same as a stale docstring or comment.

- **Call out new dependencies and setup requirements in the PR.** If a change adds, removes, or upgrades a dependency, or introduces a new setup requirement (AWS setting, IAM permission, environment variable), say which one and why in the PR description.
- **Open a PR for every change; use a topic branch, not the default branch.** All changes must be submitted as PRs so they can be revised independently. If you are not the maintainer, do not merge or close PRs or issues, and do not delete branches that would close PRs; leave a comment with your recommended action and let the maintainer handle it. Maintainers may merge or close as appropriate.
- **Rework an existing PR in place.** Usually keep the existing PR and push updates to it rather than closing it and opening a new PR for the same idea — closing loses the review history and discussion. Replace the PR only when the approach is fundamentally different or the maintainer asks. Before force-pushing, fetch the current remote head and back up that verified SHA, not the rebased local branch, using a distinct SHA-specific backup ref so later rebases do not collide with an existing ref (`git fetch origin <head-branch>`, then `remote_sha=$(git rev-parse FETCH_HEAD)` and `git push origin FETCH_HEAD:refs/heads/backup/<head-branch>-$remote_sha`, and confirm the backup ref points to `$remote_sha`), then compare `$remote_sha` with the head you started rewriting; if it differs, incorporate the newly arrived commits before continuing, then force-push with `--force-with-lease=<head-branch>:$remote_sha` so the push fails if the remote branch moves again; if anything goes wrong, restore from the backup. Exception: if the old head contains credentials, secrets, or committed scratch files, do not push that content to a remote backup — keep the backup locally, remove it from history, and rotate any exposed credential. Rebase standalone PRs on the default branch when updating an existing remote branch; rebase a stacked PR onto its updated parent branch instead.
- **Prefer small, reviewable PRs; one idea per PR.** Make each PR the minimum self-contained change for one coherent idea: a behavior change, a refactor, a test, build, or CI change, or a documentation-only change. Include only the tests, documentation, and configuration that idea requires. Two different behavior changes belong in separate PRs; split unrelated fixes the same way and cross-link the siblings. Split large efforts into a stack of small PRs with the merge order stated in each description, and list commits and what each one does so reviewers can read commit-by-commit. If an existing PR has accumulated multiple ideas, stop and split it into a stack before adding more work.
- **Don't grow a PR to satisfy a review.** Fix a finding in this PR only when the PR is incorrect, unsafe, or incomplete without the fix. If a reviewer or automated review suggests adjacent hardening, architecture work, cleanup, extra resilience, or another feature, file or cross-link a focused follow-up issue or PR and decline the suggestion for this PR rather than implementing it here. A review comment is not authorization to expand scope; ask the maintainer when the dependency is genuinely unclear.
- **Docstring wording and architecture changes are their own repo-wide PR.** Changing existing docstring text, docstring conventions, or the repository's structure/pipeline that is not required by the current behavior change is not a follow-up to tack onto an unrelated PR; open a separate PR that applies the change consistently across the whole repository, not just the files the current PR touches. Updates needed to keep docstrings and comments accurate for the behavior change in the current PR belong in that PR.
- **Say why the user might not want to merge it.** Every PR description must include a plain-English **Why you might not want to merge this** section, written for the person deciding whether to merge: state the tradeoffs, what it deliberately does not handle, and simpler alternatives considered. If there is genuinely no meaningful downside, say so in one line.
- **Address automated review comments (e.g. CodeRabbit) before flagging the PR for human review.** Verify each finding against the current code before acting. Fix it when required for this PR's scope. If the finding is incorrect, reply with the evidence and resolve the thread without opening a follow-up. If it is stale for a reason other than your push (for example, already fixed on the branch before your change), reply that it is stale and resolve the thread without opening a follow-up. If your push already fixes it, don't resolve the thread manually; automated review re-runs and supersedes it. If it is out of scope, handle it under "Don't grow a PR to satisfy a review".
- Whenever a PR modifies the way tiles are rendered, try to generate some example tiles showing the Before and After changes and put them in the PR.

## Done checklist

- [ ] Behavior verified (command run, tests, or a clear reason it can't be)
- [ ] CI is green on the latest push
- [ ] Affected docs updated
- [ ] PR description matches the final diff
- [ ] No credentials, secrets, or scratch files in the diff
- [ ] Commits are atomic and their messages explain why

## Maintaining this file

- **Update it with the code.** When architecture, entry points, commands, environment, or conventions change, update the relevant AGENTS.md in the same commit or PR. Keep any subsystem AGENTS.md files consistent with the root, and remove instructions that no longer match the code.
- **Treat contradictions as bugs.** If two rules conflict or a rule is outdated, stop and fix the contradiction first — or bring it up for a decision if fixing it is not yours to make — then follow whatever survives. Don't silently pick a rule or layer exceptions on top. If you can't follow a rule for a task, say so and what you did instead.
- **Keep this file concise and verified.** Check paths, commands, and architectural claims against the current checkout before adding them. Prefer repo-specific rules and link to other docs instead of duplicating them.
