---
description: Multi-agent infrastructure review. Three reviewers (conventions, security, operational safety) run in parallel on Sonnet, then an Opus verifier tries to disprove every finding. Opt-in, because it starts 4 agents.
argument-hint: "[files | PR number | branch]  (default: the diff against main)"
---

Run a verified, multi-agent review of an infrastructure change. Do not edit files during the
review.

## 1. Scope

Work out the change: `$ARGUMENTS` if given (files, a PR via `gh pr diff <n>`, or a branch),
otherwise `git diff $(git merge-base HEAD origin/main)` plus staged and untracked files (fall
back to `main` if there is no `origin/main`). List the changed files. If there are none, say so
and stop. If a plan file for the change exists, note its path.

## 2. Find (parallel)

Launch these three agents **in a single message** so they run concurrently, giving each the
same scope (file list, how to get the diff, and the plan path if any) and
`PLUGIN_ROOT=${CLAUDE_PLUGIN_ROOT}`, so they can read this plugin's skills and scripts:

- `glueops-devops:iac-reviewer`: conventions and correctness
- `glueops-devops:iac-security-reviewer`: security
- `glueops-devops:iac-ops-reviewer`: operational safety (SRE / etcd)

Each agent's model is set in its own frontmatter. Don't override it unless the user asked for
specific models.

## 3. Merge

Collect every finding. Merge duplicates: the same defect at the same place, even when worded
differently. A finding that **two or more reviewers reported independently** is
*corroborated*. Number all merged findings.

## 4. Verify

Launch `glueops-devops:iac-verifier` once, with `PLUGIN_ROOT=${CLAUDE_PLUGIN_ROOT}` and all findings that are **not** corroborated.
For each, include the number, file:line, the claim and the reviewer's reasoning. Corroborated
findings skip verification.

## 5. Report

- **Verdict** in one line: ship / ship after fixes / needs rework.
- **Findings**: corroborated + CONFIRMED, most severe first. Each has file:line, what is
  wrong, why, the fix, and its source (reviewer names, "corroborated" or "verified").
- **Edge cases (FYI)**: EDGE CASE items with their conditions.
- **Rejected**: just the count, plus one line each so the user can disagree.
- **Checks run**: what the agents ran and what they could not run (missing tools).

Don't add findings of your own that no agent reported. If you think one was missed, say so
separately as "not verified".
