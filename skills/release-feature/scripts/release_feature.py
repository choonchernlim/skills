#!/usr/bin/env python3
"""Carry a feature branch through its environment branches on Azure DevOps.

Purpose: find where the feature stands on its chain (feature -> develop ->
stage -> main by default), open or reuse the pull request of the current hop
with the merge strategy that hop last used, approve it as the signed-in user
and set auto-complete, report failing checks with their saved logs, merge the
first target into the feature branch before a fix, commit and push a fix, and
wait for the next change.
Usage: run in a checkout of the feature branch, whose `origin` is Azure DevOps.
  python3 release_feature.py start
  python3 release_feature.py open [--title TEXT --description-file PATH]
  python3 release_feature.py sync
  python3 release_feature.py push [--check NAME --message TEXT]
  python3 release_feature.py wait [--seen BUILD]... [--interval SECONDS] [--max-wait SECONDS]
Output: one JSON object. `status` is one of refused, needed, waiting, failing,
conflict, ready, merged, stuck, done, opened, reused, synced, pushed. `problem` says
what went wrong, and the other keys hold the facts that status needs. Exit 0
unless the arguments are wrong. Needs git 2.38 or later and the Azure CLI with
its azure-devops extension, signed in.

The chain is `release-feature.chain` in git config, space separated, else
`develop stage main`. Nothing is stored between runs: every command rebuilds
the state from git and the pull requests, so a new session resumes the run.
A fix commit carries a `Release-feature-fix: <check>` trailer; a failing run of
that check that already tested three of them stops the release. The script only
drives pull requests the signed-in user opened.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, unquote

CHAIN_KEY = "release-feature.chain"
DEFAULT_CHAIN = ("develop", "stage", "main")
TRAILER = "Release-feature-fix"
MAX_ATTEMPTS = 3
INTERVAL = 120
MAX_WAIT = 3600
# Polls in a row that may fail on the network, or leave a non-build policy pending, before wait reports it.
PATIENCE = 3
DESCRIPTION_LIMIT = 64 * 1024
NETWORK = 180
MIN_GIT = (2, 38)
APPROVED = 10
# Never prompt for credentials or messages: a prompt would hang an agent's shell.
QUIET = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_EDITOR": "true", "GIT_MERGE_AUTOEDIT": "no"}
END = "--end-of-options"
REMOTES = (
    re.compile(r"^git@ssh\.dev\.azure\.com:v3/(?P<org>[^/]+)/(?P<project>[^/]+)/(?P<repo>[^/]+?)/?$"),
    re.compile(r"^https://(?:[^@/]+@)?dev\.azure\.com/(?P<org>[^/]+)/(?P<project>[^/]+)/_git/(?P<repo>[^/]+?)/?$"),
    re.compile(r"^https://(?:[^@/]+@)?(?P<org>[^./]+)\.visualstudio\.com/(?:DefaultCollection/)?(?P<project>[^/]+)/_git/(?P<repo>[^/]+?)/?$"),
)
# The merge strategy a hop falls back to when no earlier pull request of its kind completed.
FIRST_HOP, PROMOTION = "squash", "noFastForward"
PASSED = {"approved", "notApplicable"}
PENDING = {"queued", "running"}
ERROR_LINE = re.compile(r"##\[error\]|\bFAILED\b|\bError\b|\berror:|Traceback|\bFAIL\b")


class Stop(Exception):
    """Ends a command with a status other than success; `facts` join the output."""

    def __init__(self, status: str, problem: str | None = None, **facts):
        super().__init__(problem or status)
        self.status, self.problem, self.facts = status, problem, facts


def run(*args: str, network: bool = False) -> subprocess.CompletedProcess:
    """Run a command in its own session, with no terminal to prompt on; a network call is killed whole on timeout."""
    try:
        process = subprocess.Popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                   text=True, env=os.environ | QUIET, start_new_session=True)
    except FileNotFoundError:
        raise Stop("refused", f"{args[0]} is not installed") from None
    try:
        out, err = process.communicate(timeout=NETWORK if network else None)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise Stop("refused", f"{args[0]} {args[1]} timed out after {NETWORK}s", transient=True) from None
    return subprocess.CompletedProcess(process.args, process.returncode, out, err)


def why(done: subprocess.CompletedProcess) -> str:
    return (done.stderr or done.stdout).strip()


def git(*args: str, network: bool = False) -> str:
    done = run("git", *args, network=network)
    if done.returncode:
        raise Stop("refused", f"git {args[0]} failed: {why(done)}", **({"transient": True} if network else {}))
    return done.stdout.strip()


def ok(*args: str) -> bool:
    return run("git", *args).returncode == 0


class Repo:
    """The checkout, its Azure DevOps coordinates, the feature branch and its chain."""

    def __init__(self):
        found = re.search(r"(\d+)\.(\d+)", git("version"))
        if not found or tuple(map(int, found.groups())) < MIN_GIT:
            raise Stop("refused", f"git {'.'.join(map(str, MIN_GIT))} or later is needed")
        url = run("git", "config", "--get", "remote.origin.url").stdout.strip()
        match = next((m for m in (p.match(url) for p in REMOTES) if m), None)
        if not match:
            shown = re.sub(r"//[^@/]+@", "//", url) or "no origin"
            raise Stop("refused", f"origin is not an Azure DevOps repository: {shown}")
        self.org = f"https://dev.azure.com/{unquote(match['org'])}"
        self.project, self.name = unquote(match["project"]), unquote(match["repo"]).removesuffix(".git")
        configured = run("git", "config", "--get", CHAIN_KEY).stdout.split()
        self.chain = tuple(configured) or DEFAULT_CHAIN
        branch = run("git", "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        if not branch:
            raise Stop("refused", "HEAD is detached: switch to the feature branch")
        if branch in self.chain:
            raise Stop("refused", f"{branch} is on the chain {' -> '.join(self.chain)}: switch to the feature branch")
        self.feature = branch
        self.root = git("rev-parse", "--show-toplevel")
        self.logs = os.path.join(git("rev-parse", "--absolute-git-dir"), "release-feature")
        self._me: str | None = None

    def az(self, *args: str, scoped: bool = True) -> object:
        where = ("--org", self.org) + (("--project", self.project) if scoped else ())
        done = run("az", *args, *where, "--only-show-errors", "-o", "json", network=True)
        if done.returncode:
            raise Stop("refused", f"az {' '.join(args[:3])} failed: {why(done)}", transient=True)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def invoke(self, area: str, resource: str, out_file: str | None = None, in_file: str | None = None,
               **route: str) -> object:
        params = [f"{key}={value}" for key, value in {"project": self.project, **route}.items()]
        extra = ("--accept-media-type", "text/plain", "--out-file", out_file) if out_file else ()
        if in_file:
            extra = ("--http-method", "PATCH", "--in-file", in_file, "--api-version", "7.1")
        return self.az("devops", "invoke", "--area", area, "--resource", resource,
                       "--route-parameters", *params, *extra, scoped=False)

    def prs(self, target: str, status: str, source: str | None = None, top: int = 20) -> list[dict]:
        args = ["repos", "pr", "list", "--repository", self.name, "--target-branch", target,
                "--status", status, "--top", str(top)]
        if source:
            args += ["--source-branch", source]
        return list(self.az(*args) or [])

    @property
    def me(self) -> str:
        """The signed-in user's unique name, lowercased, as pull requests record their creator and reviewers."""
        if self._me is None:
            done = run("az", "account", "show", "--query", "user.name", "-o", "tsv", network=True)
            if done.returncode or not done.stdout.strip():
                raise Stop("refused", f"az account show failed: {why(done)}: run az login")
            self._me = done.stdout.strip().lower()
        return self._me

    def web(self, path: str = "") -> str:
        return f"{self.org}/{quote(self.project)}/_git/{quote(self.name)}{path}"

    def hops(self) -> list[tuple[str, str]]:
        return list(zip((self.feature, *self.chain[:-1]), self.chain))


def tip(ref: str) -> str | None:
    done = run("git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return done.stdout.strip() or None


def contained(into: str, ref: str) -> bool:
    """Whether merging `ref` into `into` would change nothing: every change of `ref` is already there."""
    done = run("git", "merge-tree", "--write-tree", into, ref)
    return done.returncode == 0 and done.stdout.split("\n", 1)[0] == git("rev-parse", f"{into}^{{tree}}")


def source_commit(pr: dict) -> str | None:
    return (pr.get("lastMergeSourceCommit") or {}).get("commitId")


def fetch(repo: Repo) -> None:
    git("fetch", "--quiet", "--prune", "origin", network=True)
    local, remote = tip(repo.feature), tip(f"origin/{repo.feature}")
    if remote is None:
        raise Stop("refused", f"{repo.feature} is not on origin: push it first")
    if local != remote and not ok("merge-base", "--is-ancestor", remote, local):
        if not ok("merge-base", "--is-ancestor", local, remote):
            raise Stop("refused", f"{repo.feature} and origin/{repo.feature} have diverged: reconcile them first")
        git("merge", "--quiet", "--ff-only", f"origin/{repo.feature}")


def unpushed(repo: Repo) -> int:
    return int(git("rev-list", "--count", f"origin/{repo.feature}..{repo.feature}"))


def hop_state(repo: Repo, index: int, source: str, target: str, landed: list[str]) -> dict:
    """One hop: open, merged, abandoned or needed. `landed` holds the first hop's latest completed merge commit."""
    hop = {"source": source, "target": target}
    active = repo.prs(target, "active", source, top=1)
    if active:
        return hop | {"state": "open", "pr": active[0]["pullRequestId"]}
    source_tip = tip(f"origin/{source}")
    completed = repo.prs(target, "completed", source, top=5)
    # A later develop change to the same lines can make the tree check miss a squash merge, so a promotion
    # also counts as merged once the first hop's latest merge commit reached its target. The first hop needs a
    # completed pull request too: a branch with no commits of its own is contained in its target without ever merging.
    if (contained(f"origin/{target}", f"origin/{repo.feature}") and (index or completed)
            or any(source_commit(pr) == source_tip for pr in completed)
            or (index and any(ok("merge-base", "--is-ancestor", commit, f"origin/{target}") for commit in landed))):
        return hop | {"state": "merged"}
    dropped = repo.prs(target, "abandoned", source, top=1)
    if dropped and source_commit(dropped[0]) == source_tip:
        return hop | {"state": "abandoned", "pr": dropped[0]["pullRequestId"]}
    return hop | {"state": "needed"}


def chain_state(repo: Repo) -> tuple[list[dict], int | None]:
    """Each hop's state, and the index of the first hop not merged, or None when the feature reached the end."""
    pairs, hops, landed = repo.hops(), [], []
    for index, (source, target) in enumerate(pairs):
        if index == 1:
            landed = [commit for pr in repo.prs(repo.chain[0], "completed", repo.feature, top=1)
                      if (commit := (pr.get("lastMergeCommit") or {}).get("commitId")) and tip(commit)]
        hops.append(hop_state(repo, index, source, target, landed))
        if hops[-1]["state"] != "merged":
            later = [{"source": s, "target": t, "state": "later"} for s, t in pairs[index + 1:]]
            return hops + later, index
    return hops, None


def save_log(repo: Repo, build: int, log: int) -> tuple[str, list[str]]:
    os.makedirs(repo.logs, exist_ok=True)
    path = os.path.join(repo.logs, f"build-{build}-log-{log}.txt")
    if not os.path.exists(path):
        repo.invoke("build", "logs", out_file=path, buildId=str(build), logId=str(log))
    with open(path, encoding="utf-8", errors="replace") as handle:
        errors = [line.rstrip()[:300] for line in handle if ERROR_LINE.search(line)]
    return path, errors[-20:]


def build_run(repo: Repo, build: int) -> dict:
    found = repo.az("pipelines", "runs", "show", "--id", str(build))
    return {"build": build, "pipeline": found["definition"]["name"], "result": found.get("result"),
            "queued": found.get("queueTime")}


def failed_logs(repo: Repo, build: int) -> list[dict]:
    logs = []
    for record in (repo.invoke("build", "timeline", buildId=str(build)) or {}).get("records", []):
        if record.get("result") == "failed" and record.get("type") == "Task" and record.get("log"):
            path, errors = save_log(repo, build, int(record["log"]["id"]))
            logs.append({"task": record["name"], "path": path, "errors": errors})
    return logs


def attempts(repo: Repo, check: str, since: str, until: str | None) -> int:
    """Fix commits for `check` made on the feature branch after its pull request opened and before the run queued."""
    window = [f"--since={since}"] + ([f"--until={until}"] if until else [])
    values = git("log", "--first-parent", *window, f"--format=%(trailers:key={TRAILER},valueonly)",
                 END, f"origin/{repo.feature}")
    return sum(line.strip() == check for line in values.splitlines())


def review(repo: Repo, pr_id: int, index: int, seen: set[int]) -> dict:
    """The current hop's pull request: merged, waiting, failing, ready, conflict or stuck, with its checks."""
    pr = repo.az("repos", "pr", "show", "--id", str(pr_id), scoped=False)
    facts = {"pr": pr_id, "title": pr.get("title"), "url": repo.web(f"/pullrequest/{pr_id}")}
    if pr["status"] == "completed":
        return facts | {"status": "merged"}
    if pr["status"] == "abandoned":
        return facts | {"status": "stuck", "problem": f"pull request {pr_id} was abandoned"}
    creator = pr.get("createdBy") or {}
    if (creator.get("uniqueName") or "").lower() != repo.me:
        return facts | {"status": "stuck", "problem": f"pull request {pr_id} was opened by "
                        f"{creator.get('displayName', 'someone else')}; this run drives only its own"}
    for reviewer in pr.get("reviewers", []):
        if reviewer.get("vote", 0) < 0:
            verdict = "rejected it" if reviewer["vote"] == -10 else "is waiting for the author"
            return facts | {"status": "stuck", "problem": f"{reviewer.get('displayName')} {verdict}"}
    if pr.get("mergeStatus") == "conflicts":
        if index == 0:
            return facts | {"status": "conflict", "problem": "the feature branch conflicts with its target: run sync"}
        return facts | {"status": "stuck", "problem": f"{pr['sourceRefName']} conflicts with {pr['targetRefName']}"}
    checks, failing, pending, waiting_on = [], [], False, []
    for evaluation in repo.az("repos", "pr", "policy", "list", "--id", str(pr_id), scoped=False) or []:
        config = evaluation["configuration"]
        if not config.get("isBlocking", True) or not config.get("isEnabled", True):
            continue
        kind, status = config["type"]["displayName"], evaluation["status"]
        build = (evaluation.get("context") or {}).get("buildId")
        build = int(build) if build is not None else None
        checks.append({"policy": kind, "status": status, **({"build": build} if build else {})})
        if status in PASSED:
            continue
        if build is not None and status not in PENDING:
            failing.append(build)
        elif kind == "Build" and status in PENDING:
            pending = True
        elif status in PENDING:
            waiting_on.append(kind)
        else:
            return facts | {"status": "stuck", "checks": checks, "problem": f"the '{kind}' policy is {status}"}
    found, handled = [], []
    for build in failing:
        item = build_run(repo, build)
        if build in seen:
            handled.append(item)
            continue
        if item["result"] == "canceled":
            return facts | {"status": "stuck", "checks": checks, "problem": f"{item['pipeline']} run {build} was canceled"}
        item["attempts"] = attempts(repo, item["pipeline"], pr["creationDate"], item.pop("queued"))
        if item["attempts"] >= MAX_ATTEMPTS:
            return facts | {"status": "stuck", "checks": checks, "failing": [item],
                            "problem": f"{item['pipeline']} still fails after {item['attempts']} fixes"}
        found.append(item | {"logs": failed_logs(repo, build)})
    facts |= {"checks": checks, "handled": [item["pipeline"] for item in handled], "waiting_on": waiting_on}
    if found:
        return facts | {"status": "failing", "failing": found}
    return facts | {"status": "waiting" if pending or handled or waiting_on else "ready"}


def where(repo: Repo, seen: set[int] = frozenset()) -> dict:
    fetch(repo)
    hops, index = chain_state(repo)
    facts = {"feature": repo.feature, "chain": list(repo.chain), "hops": hops, "unpushed": unpushed(repo),
             "repository": repo.web()}
    if index is None:
        return facts | {"status": "done"}
    hop = hops[index]
    facts |= {"hop": index, "source": hop["source"], "target": hop["target"]}
    if hop["state"] == "needed":
        return facts | {"status": "needed"}
    if hop["state"] == "abandoned":
        return facts | {"status": "stuck", "pr": hop["pr"],
                        "problem": f"pull request {hop['pr']} with this content was abandoned"}
    return facts | review(repo, hop["pr"], index, set(seen))


def start(repo: Repo, _args) -> dict:
    return where(repo)


def strategy(repo: Repo, index: int, source: str, target: str) -> tuple[str, str | None]:
    """The merge strategy and title of the last completed pull request of this hop's kind, else the fallback."""
    for pr in repo.prs(target, "completed"):
        from_branch = pr["sourceRefName"].removeprefix("refs/heads/")
        if (from_branch == source) if index else (from_branch not in repo.chain):
            options = pr.get("completionOptions") or {}
            chosen = options.get("mergeStrategy") or ("squash" if options.get("squashMerge") else None)
            if chosen:
                return chosen, pr.get("title")
    return (PROMOTION if index else FIRST_HOP), None


def literal(value: str, what: str) -> str:
    """az reads a file for any value that starts with @, so a value that does would post a local file."""
    if value.startswith("@"):
        raise Stop("refused", f"{what} starts with @, which az would read as a file name")
    return value


def description(repo: Repo, path: str) -> str:
    """A description file the agent wrote: a regular file of the user's under the checkout or the temp folder.

    Dotfiles and git-ignored files are refused, so a secret such as .env cannot become a pull request description.
    """
    real = os.path.realpath(path)
    folders = {os.path.realpath(folder) for folder in (repo.root, tempfile.gettempdir(), os.environ.get("TMPDIR", "/tmp"))}
    inside = [folder for folder in folders if os.path.commonpath([real, folder]) == folder]
    if os.path.islink(path) or not os.path.isfile(real) or not inside:
        raise Stop("refused", "--description-file must be a regular file inside the checkout or the temp folder")
    if os.stat(real).st_uid != os.getuid():
        raise Stop("refused", "--description-file must be owned by you")
    if any(part.startswith(".") for folder in inside for part in os.path.relpath(real, folder).split(os.sep)):
        raise Stop("refused", "--description-file must not be a dotfile or sit in a dot folder")
    if os.path.commonpath([real, repo.root]) == repo.root and ok("check-ignore", "--quiet", END, real):
        raise Stop("refused", "--description-file is ignored by git: it may hold a secret")
    if os.path.getsize(real) > DESCRIPTION_LIMIT:
        raise Stop("refused", f"--description-file is over {DESCRIPTION_LIMIT // 1024} KB")
    with open(real, encoding="utf-8") as handle:
        return literal(handle.read().strip(), "--description-file content")


def open_hop(repo: Repo, args) -> dict:
    state = where(repo)
    if state["status"] not in ("needed", "waiting", "failing", "ready"):
        return state
    index, source, target = state["hop"], state["source"], state["target"]
    chosen, last_title = strategy(repo, index, source, target)
    if last_title and last_title.startswith("@"):
        last_title = None
    if args.title:
        literal(args.title, "--title")
    if state["status"] == "needed":
        if index == 0 and not (args.title and args.description_file):
            raise Stop("refused", "the first hop needs --title and --description-file, written from the repository's pull request template")
        create = ["repos", "pr", "create", "--repository", repo.name, "--source-branch", source,
                  "--target-branch", target, f"--title={args.title or last_title or source.capitalize()}"]
        if args.description_file:
            # The = form keeps a line that starts with "-" from reading as an option.
            create.append(f"--description={description(repo, args.description_file)}")
        pr_id = repo.az(*create)["pullRequestId"]
        made = "opened"
    else:
        pr_id, made = state["pr"], "reused"
    vote = repo.az("repos", "pr", "set-vote", "--id", str(pr_id), "--vote", "approve", scoped=False)
    if (vote or {}).get("vote") != APPROVED:
        raise Stop("stuck", f"your approval on pull request {pr_id} was not recorded", pr=pr_id)
    repo.az("repos", "pr", "update", "--id", str(pr_id), "--auto-complete", "true", "--delete-source-branch", "false",
            "--squash", "true" if chosen == "squash" else "false", scoped=False)
    if chosen not in ("squash", "noFastForward"):
        os.makedirs(repo.logs, exist_ok=True)
        body = os.path.join(repo.logs, f"pr-{pr_id}-completion.json")
        with open(body, "w", encoding="utf-8") as handle:
            json.dump({"completionOptions": {"mergeStrategy": chosen, "deleteSourceBranch": False}}, handle)
        repo.invoke("git", "pullRequests", in_file=body, repositoryId=repo.name, pullRequestId=str(pr_id))
    result = {"status": made, "pr": pr_id, "url": repo.web(f"/pullrequest/{pr_id}"), "hop": index,
              "source": source, "target": target, "strategy": chosen}
    if index:
        # What a promotion carries: everything on its source, not only this feature.
        commits = git("log", "--oneline", "--no-merges", END, f"origin/{target}..origin/{source}").splitlines()
        result |= {"carries": len(commits), "commits": commits[:50]}
    return result


def conflicted() -> list[str]:
    return git("diff", "--name-only", "--diff-filter=U").splitlines()


def sync(repo: Repo, _args) -> dict:
    """Merge the latest first target into the feature branch, so a fix lands on what the chain holds."""
    target = repo.chain[0]
    if ok("rev-parse", "--verify", "--quiet", "MERGE_HEAD"):
        if tip("MERGE_HEAD") != tip(f"origin/{target}"):
            raise Stop("refused", f"a merge of something other than origin/{target} is in progress: finish or abort it first")
        if files := conflicted():
            raise Stop("conflict", "resolve and stage these files, then run sync again", files=files)
        git("commit", "--quiet", "--no-edit")
        return {"status": "synced", "head": tip("HEAD"), "merged": target}
    if git("status", "--porcelain", "--untracked-files=no"):
        raise Stop("refused", "commit or drop the uncommitted changes before sync")
    fetch(repo)
    if contained("HEAD", f"origin/{target}"):
        return {"status": "synced", "head": tip("HEAD"), "merged": None}
    done = run("git", "merge", "--quiet", "--no-ff", "--no-edit", f"origin/{target}", network=True)
    if done.returncode:
        if files := conflicted():
            raise Stop("conflict", "resolve and stage these files, then run sync again", files=files)
        raise Stop("refused", f"git merge failed: {why(done)}")
    return {"status": "synced", "head": tip("HEAD"), "merged": target}


def foreign(repo: Repo) -> list[str]:
    """Unpushed commits that are neither a fix this skill made nor a merge of the first target."""
    first, odd = f"origin/{repo.chain[0]}", []
    for line in git("rev-list", "--first-parent", "--parents", f"origin/{repo.feature}..HEAD").splitlines():
        commit, *parents = line.split()
        trailer = git("log", "-1", f"--format=%(trailers:key={TRAILER},valueonly)", commit).strip()
        if not trailer and not (len(parents) == 2 and ok("merge-base", "--is-ancestor", parents[1], first)):
            odd.append(git("log", "-1", "--format=%h %s", commit))
    return odd


def push(repo: Repo, args) -> dict:
    """Commit the staged fix with its trailer and push the feature branch, never forced."""
    if ok("rev-parse", "--verify", "--quiet", "MERGE_HEAD"):
        raise Stop("refused", "a sync merge is still open: run sync to conclude it first")
    if not args.with_unpushed and (odd := foreign(repo)):
        raise Stop("refused", "these unpushed commits are not this run's fixes or syncs; ask the user, "
                              "then run push --with-unpushed to send them", files=odd)
    if git("diff", "--cached", "--name-only"):
        if not (args.check and args.message):
            raise Stop("refused", "a staged fix needs --check and --message")
        state = where(repo)
        if state["status"] not in ("failing", "waiting"):
            raise Stop("refused", f"the hop is {state['status']}, so there is no fix to push: {state.get('problem') or 'nothing fails'}")
        names = {item["pipeline"] for item in state.get("failing", [])} | set(state.get("handled", []))
        if args.check not in names:
            raise Stop("refused", f"--check must name a failing pipeline of the current hop: {sorted(names) or 'none fails'}")
        git("commit", "--quiet", "-m", args.message, "--trailer", f"{TRAILER}: {args.check}")
    elif not git("rev-list", f"origin/{repo.feature}..HEAD"):
        raise Stop("refused", "nothing is staged and nothing is unpushed")
    done = run("git", "push", "--quiet", "origin", f"HEAD:refs/heads/{repo.feature}", network=True)
    if done.returncode:
        raise Stop("refused", f"git push failed: {why(done)}")
    git("fetch", "--quiet", "origin", repo.feature, network=True)
    return {"status": "pushed", "head": tip("HEAD"), "branch": repo.feature}


def wait(repo: Repo, args) -> dict:
    """Poll until the run needs the agent: a merge or new hop, a new failure, a conflict, a stop, or the end."""
    seen, deadline = set(args.seen), time.monotonic() + args.max_wait
    first_hop, errors, stalled, state = None, 0, 0, {}
    while True:
        fresh = None
        try:
            fresh = state = where(repo, seen)
            errors = 0
        except Stop as stop:
            errors += 1
            if not stop.facts.get("transient") or errors >= PATIENCE:
                raise
        if fresh:
            first_hop = state.get("hop") if first_hop is None else first_hop
            if state.get("hop") != first_hop:
                return state | {"moved_from": first_hop}
            if state["status"] in ("needed", "merged", "conflict", "stuck", "done", "failing"):
                return state
            stalled = stalled + 1 if state.get("waiting_on") else 0
            if stalled >= PATIENCE:
                return state | {"status": "stuck", "problem": f"waiting on the {', '.join(state['waiting_on'])} policy"}
        if time.monotonic() + args.interval > deadline:
            return {"status": "waiting"} | state | {"timed_out": True}
        time.sleep(args.interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="Carry a feature branch through its environment branches on Azure DevOps.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="report each hop and the current hop's pull request")
    open_cmd = commands.add_parser("open", help="open or reuse the current hop's pull request, approve it, set auto-complete")
    open_cmd.add_argument("--title", help="the first hop's title")
    open_cmd.add_argument("--description-file", help="the first hop's description, from the pull request template")
    commands.add_parser("sync", help="merge the first target into the feature branch, or conclude that merge")
    push_cmd = commands.add_parser("push", help="commit the staged fix with its trailer, then push the feature branch")
    push_cmd.add_argument("--check", help="the failing pipeline a staged fix is for")
    push_cmd.add_argument("--message", help="the fix commit's message")
    push_cmd.add_argument("--with-unpushed", action="store_true",
                          help="also send unpushed commits that are not this run's, when the user said yes")
    wait_cmd = commands.add_parser("wait", help="poll until the run needs the agent")
    wait_cmd.add_argument("--seen", type=int, action="append", default=[], metavar="BUILD",
                          help="a failing build already handled, so its failure does not end the wait")
    wait_cmd.add_argument("--interval", type=int, default=INTERVAL, help="seconds between polls")
    wait_cmd.add_argument("--max-wait", type=int, default=MAX_WAIT, help="seconds before reporting with timed_out")
    args = parser.parse_args()
    if args.command == "push" and args.check and ("\n" in args.check or "\r" in args.check):
        parser.error("--check is one line")
    handler = {"start": start, "open": open_hop, "sync": sync, "push": push, "wait": wait}[args.command]
    try:
        result = handler(Repo(), args)
    except Stop as stop:
        facts = {key: value for key, value in stop.facts.items() if key != "transient"}
        result = {"status": stop.status, "problem": stop.problem, **facts}
    except (OSError, ValueError, KeyError) as error:
        result = {"status": "refused", "problem": f"{type(error).__name__}: {error}"}
    print(json.dumps({"problem": None} | result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
