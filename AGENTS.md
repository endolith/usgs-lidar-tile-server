# AGENTS.md

This repository is the USGS 3DEP LiDAR tile server: it downloads LiDAR point clouds, builds digital surface models (DSMs), and serves web-map tiles.

These rules apply to anyone — human or agent — changing the code.

## Quick commands

```powershell
# Remove cached Statue of Liberty test tiles so the run regenerates them
Remove-Item -Path "./*/18/77154/98583.jpg" -ErrorAction SilentlyContinue

# Direct Python test (conda env with GDAL/PDAL, AWS credentials configured)
$env:SERVER_VERSION="local-test"
python test_multiple_methods.py
```

See `LOCAL_TESTING.md` for the Docker and AWS Lambda local-testing procedures, and `README.md` / `DEPLOYMENT.md` for the rest of the workflow.

## Before writing code

- **Don't reinvent the wheel.** Check other branches, old PRs and issues, and upstream projects first. If a working implementation exists, port it instead of writing a second, weaker one. Always give attribution and links for anything borrowed, and verify license compatibility.
- **Read the documentation** for the APIs and formats you touch (PDAL stages, EPT, CloudFront, GIS formats) before implementing.
- **Search the web for existing implementations.** When you hit a problem, check whether someone else has already solved it, and draw inspiration and precedent from similar open-source projects.
- **Prefer an existing library** over a custom implementation when it fits; **ask first** before adding a dependency — propose it rather than silently adding one.

## Code changes

- **Keep diffs minimal and readable.** Reviewers should see only the changes the task requires. Don't move, rename, reorder, or reformat unrelated code, tests, comments, or documentation. If a move or rename is genuinely needed, do it in its own commit and explain why. Don't mix behavior changes with refactoring or renaming: combining them makes the diff unreadable.
- **Inspect the staged diff before committing.** Check `git diff --cached --stat` and the full diff for deleted tests, comments, moved blocks, and formatting-only changes. Every deletion or move must be intentional and called out in the commit message; formatting-only changes should not be mixed with behavior changes.
- **Don't rewrite or replace test files wholesale.** Keep existing test names and docstrings; update expectations minimally and append regression cases. Delete a test only when its behavior is demonstrably obsolete, and explain the deletion in the commit message.
- **Always write or update tests** when changing code. New behavior gets tests; bug fixes get regression tests. **Every test function must have a docstring** explaining what behavior it verifies and why.
- **Don't delete, reword, or reformat comments, TODOs, or docs that are still accurate.** Comments explain *why* — intent, edge cases, trade-offs — not *what*. If a comment only restates the code, make the code clearer instead. Historical context that explains current behavior is worth keeping. Keep the author's wording while it remains accurate; edit only what the change makes wrong. Wording-only changes are churn.
- **Update all affected documentation** in the same change: README, code comments/docstrings, and any guides the change affects. Update this AGENTS.md if the development guidelines change or there is something non-obvious that an agent needs to know in future jobs. If the project has translated READMEs, update them too when a change affects the English README.
- **Verify behavior by running it**, not by reading the diff. When a change is hard to test, say so and give a manual command or example.
- **Don't hand-edit generated artifacts.**
- **Never commit credentials, secrets, or agent-generated scratch files** (summary notes, chat dumps, session logs).

## Commits

- Make every commit a **small, self-contained, working unit** that completes one coherent idea and nothing else. Its tests, documentation, and related configuration belong in the same commit. History should read as if each commit was correct the first time.
- **Fold follow-up fixes into the commit that caused them** (`git rebase -i` with `fixup`) instead of stacking "fix" commits.
- **Write comprehensive messages.** Subject: a concise summary; body: the problem, the chosen approach, and trade-offs. Avoid meta-commentary about the commit process.
- **Use Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `perf:`, `build:`, `chore:`).
- Reference related issues (`Fixes #N` only when the PR fully resolves the issue; use `Partially addresses #N` for partial work).
- **Never commit agent-generated scratch files** (summary notes, chat dumps, session logs). If one is accidentally committed in an unmerged branch, remove it from history with `git rebase -i` rather than adding a "delete file" commit that leaves an add-then-delete pair.
- The human is the author; the agent is co-author (`Co-authored-by:` trailer).

## Writing commit messages and PR descriptions

Write for someone who has never opened the files, has no access to the conversation that produced the change, and will read this months later. The diff shows *what* changed; the message must supply the model of the system in which the change makes sense.

1. **Lead with the change.** One sentence: what changed and where. Then explain it properly.
2. **State the old behaviour as a spec.** What did the code assume, and what actually happens at runtime? Do not assume the reader can reconstruct it from function names or from the new code.
3. **Describe mechanisms, not verdicts.** Replace "flaky", "racy", "wrong" and "broken" with the sequence of events that produces the failure, quoting real input and output where possible. A label says something is bad; a mechanism says why.
4. **Explain how the old behaviour could look fine.** Where a false positive is possible, say what the passing case was actually measuring. That is usually the central insight, and it is the part a future reader cannot recover from the diff.
5. **Make the causal chain explicit and ordered.** Because A, B had no value; because B was absent, C could only guess. Use concrete nouns instead of "this" or "it" when the referent was a sentence or two back.
6. **Separate what changed from what deliberately did not.** Name the non-goal, and say where displaced responsibility or coverage now lives ("we no longer check X here; X is covered in Y"), so the next reader does not assume a gap.
7. **Keep it self-contained.** Describe the problem in words before citing issue or PR numbers, define terms on first use, and do not rely on the reader having followed the history. Links are supporting evidence, never the explanation: if understanding the change requires opening another issue or PR, the message is incomplete.
8. **Use prose for reasoning, bullets for parallel facts.** Complete sentences, one idea each. Length is not the constraint; clarity is. Chopping prose into Simple English does not make it clearer.

If you had to ask questions to understand your own change, those questions and their answers belong in the message.

**Template:**

```
<one sentence: what changed, and where>
<background: how the thing behaves today, in terms a newcomer can follow>
<problem: the concrete failure, with real evidence, and why it could look fine>
<change: what now happens, what deliberately does not, and where that moved>
```

## PRs and issues

- **Always open a PR for your work; use a topic branch, not `main`.** All changes must be submitted as PRs so they can be revised independently. This applies to every agent, including cloud agents in ephemeral sandboxes: never finish a task without opening a PR, since the sandbox filesystem is lost when the session ends. Do not merge or close PRs or issues, and do not delete branches that would close PRs; leave a comment with your recommended action and let the maintainer handle it.
- **Rework an existing PR in place.** Back up the remote PR head by its verified SHA before a force-push (`git fetch origin <head-branch>`, `git push origin <remote-sha>:refs/heads/backup/<head-branch>`, and confirm the backup ref with `git ls-remote origin refs/heads/backup/<head-branch>`), then force-push with `--force-with-lease=<head-branch>:<remote-sha>`. If anything goes wrong, restore from the backup.
- **Rebase on the default branch** when editing an existing remote branch, so it runs against the latest test suite and the merge history is less messy.
- **Prefer small, reviewable PRs.** Each PR should have one scope; split unrelated fixes into separate PRs and cross-link related PRs and issues. For stacked PRs, list the merge order and what each commit does so reviewers can read commit-by-commit.
- **Don't expand a PR's scope** because a reviewer mentioned an out-of-scope issue; fix that separately and rebase on top.
- **Address automated review comments (e.g. CodeRabbit) before flagging the PR for human review.** Verify each finding against the current code before acting — some comments are stale (superseded by a later push) or out of scope (fix those in their own PR). When a thread is addressed, resolve it with an explanatory reply stating why, not silently. Each round only surfaces new or still-unresolved findings; CodeRabbit's Autofix checkboxes and Prompt-for-AI blocks are optional conveniences.
- **Unrelated docstring wording and architecture changes are their own repo-wide PR.** Changing existing docstring text, docstring conventions, or the repository's structure/pipeline is not a follow-up to tack onto an unrelated PR; open a separate PR that applies the change consistently across the whole repository, not just the files the current PR touches. Correcting a docstring that a behavior change in the current PR made inaccurate belongs in that same change.
- PR description: **Background** (what should work), **Problem** (what is wrong), **Visible symptoms**, **What this changes** (scope and non-goals), **Why you might not want to merge this**, **Tests**, **Related work** (when stacked PRs or merge order matter). It should stand alone for a reviewer who has not read the issue or agent chat.
- **Say why the user might not want to merge it.** Every PR description must include a plain-English **Why you might not want to merge this** section, written for the person deciding whether to merge rather than for someone auditing the diff. State the tradeoffs the change accepts (a new dependency, a behavior or public-API change, extra latency, migration cost, new failure modes), what it deliberately does not handle, and any simpler or alternative ways to get the same result that were considered and why they were not chosen. If there is genuinely no meaningful downside, say so in one line rather than leaving the section out. This is the case against taking the change, not a restatement of it.

## Done checklist

- [ ] Behavior verified (command run, tests, or a clear reason it can't be)
- [ ] New logic has tests with docstrings (where the project has tests)
- [ ] Affected docs updated (README, docstrings, AGENTS.md)
- [ ] No credentials, secrets, or scratch files in the diff
- [ ] Commits are atomic and their messages explain why
- [ ] PR references fully resolved issues with `Fixes #` and partial work with `Partially addresses #`
