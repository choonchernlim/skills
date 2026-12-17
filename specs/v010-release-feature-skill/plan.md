# v010 Plan

- [x] Record the spec and plan → verify: both files exist
- [x] Script skeleton `release_feature.py`: host detection (an Azure DevOps remote, else refuse), the chain from
  `release-feature.chain` or the default, the feature branch, and a `start` command that maps each hop to open,
  merged or missing → verify: fixture tests for the chain, the refusal and hop detection pass
- [x] Probe the Azure DevOps CLI against a real repository, read-only: a pull request's policy evaluations, the failing build's
  timeline and log through `az devops invoke` → verify: the commands and JSON paths are noted in the script and match
  a real pull request
- [x] `open` (always the current hop): reuse or create the pull request, copy the merge strategy and title from the last completed pull
  request of that hop with the fallback, vote approve, set auto-complete without deleting the source branch → verify:
  fixture tests for reuse, copy, fallback, and the vote and auto-complete calls
- [x] `start` reports the current hop's pull request state, policy results, each failing check with the path of its saved log
  excerpt, the stuck reasons and the fix-attempt count, kept as a commit trailer on the feature branch → verify: a
  fixture test for each stuck reason and for the 3-attempt cap
- [x] `sync`: merge the first target into the feature branch before a fix and report conflicts; `wait`: poll every
  2 minutes and exit with the change → verify: fixture tests for a clean sync, a conflicting sync and each `wait` exit
- [x] `SKILL.md`: the steps (start, open, wait, fix through the feature branch, next hop, stop when stuck), the
  approval sentence and the frontmatter's `allowed-tools`, matching merge-worktree's shape → verify: docsmith lint
  passes and the file is under the sibling skills' length
- [x] `README.md` row and the `AGENTS.md` Where Things Live rows → verify: `scripts/test_agents_md.py` passes
- [x] Global rule: add the `/release-feature` exception to `dotfiles/home/ai/AGENTS.md`, next to the merge-worktree
  and review-feature exceptions → verify: no other rule there contradicts it
- [x] Live read-only check: run `start` in a real repository on a branch whose pull requests exist → verify: the
  output matches that pull request in Azure DevOps
- [x] `scripts/check --full`, then the pre-commit review passes (simplify, cohesion, bugs; security, because the
  script runs shell commands and pushes) → verify: checks pass and confirmed findings are fixed
- [ ] Show both diffs (skills and dotfiles) for approval

## Files Touched

- `skills/release-feature/SKILL.md` (new)
- `skills/release-feature/scripts/release_feature.py` (new)
- `skills/release-feature/scripts/test_release_feature.py` (new)
- `README.md` (skills table)
- `AGENTS.md` (Where Things Live)
- `scripts/checks.json` (the new test, if the runner lists tests one by one)
- `~/.dotfiles/home/ai/AGENTS.md:12` (approval exception)
