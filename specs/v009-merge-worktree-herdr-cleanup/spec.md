# v009: Merge Worktree Herdr Cleanup

Under Herdr, `/merge-worktree` sometimes lands the merge and deletes the worktree's files, but the
worktree's workspace stays open in Herdr until the user prompts for it.

## Shared Understanding

- **Symptom.** The merge lands, git removes the files, and the workspace lingers in Herdr.
- **Root cause (most likely).** `herdr_workspace()` in `merge_worktree.py` returns `None` for two
  different reasons: Herdr listed the worktree with no open workspace, or the `herdr worktree list`
  call failed, timed out (10 s), or returned unparsable output. `cleanup` treats both as "not under
  Herdr" and runs plain `git worktree remove`, which never touches the workspace.
- **Evidence.** In a scratch repo, a worktree made by `herdr worktree create` (the grill-me handoff
  path, which the user says is always the source) is found and closed correctly by `cleanup`, even
  with a running pane and ignored files. So the happy path works; the fallback is what bites.
  The transient lookup failure is inferred, not observed, so the change also makes the fallback
  visible.
- **Fix.**
  - Under `HERDR_ENV=1`, try the lookup up to 3 times, 1 s apart.
  - If it still errors, `cleanup` refuses: `status: refused`, the Herdr error in `problem`, nothing
    removed, so the agent can rerun `cleanup`.
  - A successful lookup that lists no workspace for the path still uses git, now with a `warnings`
    entry, so a silent fallback under Herdr cannot go unnoticed.
- **No `herdr` binary.** When `HERDR_ENV=1` but `herdr` is not on PATH, there is no workspace to
  close, so `cleanup` uses git as before, with the same warning.
- **Out of scope.** `finish` (already logs its own failures), grill-me's `new_worktree.py`, workspaces
  made by hand (`herdr worktree remove` rejects them with `not_linked_worktree`).

## Assumptions

- Confirmed: failing worktrees come from the grill-me handoff.
- Confirmed: on a persistent lookup error, refuse and remove nothing.
- Unconfirmed: that a transient lookup failure is the actual trigger. The warning proves or
  disproves it on the next occurrence.
- `skills/merge-worktree/SKILL.md` already has an uncommitted edit from before this change; this
  change adds to it and leaves the rest.

## Definition of Done

- `cleanup` under a fake Herdr whose first `list` call fails still returns `removing` and closes the
  workspace.
- `cleanup` under a fake Herdr whose `list` always fails returns `refused`, with the worktree folder
  and branch intact and no `remove` call.
- `cleanup` under a fake Herdr that lists no workspace for the path removes via git and carries a
  warning.
- `cleanup` with `HERDR_ENV=1` and no `herdr` on PATH removes via git, as before.
- Outside Herdr, behaviour and output are unchanged.
- `scripts/check --full` is green.
