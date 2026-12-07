# v009 Plan: Merge Worktree Herdr Cleanup

- [x] Add fixtures to `test_merge_worktree.py`: fake-Herdr modes `flaky` (first `list` fails), `down`
  (`list` always fails), and `unlisted` (`list` shows no workspace); three tests that fail on today's
  code, plus one for a missing `herdr` binary that must keep using git → verify: `python3 skills/merge-worktree/scripts/test_merge_worktree.py` fails on exactly the
  three new tests
- [x] In `merge_worktree.py`, make `herdr_workspace()` try the lookup up to 3 times, 1 s apart, and
  raise `Stop("refused", ...)` when it still fails; keep returning `None` for a clean "no workspace" →
  verify: the `flaky` and `down` tests pass
- [x] In `cleanup`, add a `warnings` entry to the git result when `HERDR_ENV=1` and no workspace was
  found → verify: the `unlisted` test passes and the non-Herdr tests' output is unchanged
- [x] Update `SKILL.md` step 6: `refused` from a Herdr lookup means nothing was removed, rerun
  `cleanup`; `removed` with a warning means close the workspace by hand → verify: docsmith lint passes
  via `scripts/check --impacted`
- [x] Run the checks → verify: `scripts/check --full` exits 0

## Files Touched

- `skills/merge-worktree/scripts/merge_worktree.py`: `herdr_workspace()`, `cleanup()`
- `skills/merge-worktree/scripts/test_merge_worktree.py`: `FAKE_HERDR`, `herdr_cleanup()`, three tests,
  the test list
- `skills/merge-worktree/SKILL.md`: step 6
- `specs/v009-merge-worktree-herdr-cleanup/`: this spec and plan
