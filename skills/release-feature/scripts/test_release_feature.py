#!/usr/bin/env python3
"""Self-test for release_feature.py.

Purpose: prove each release rule against throwaway repositories and a fake
`az` that plays Azure DevOps from a JSON world, so a change cannot open the
wrong hop, lose the merge strategy, push without its trailer, or miss a stop.
Usage: python3 scripts/test_release_feature.py
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "release_feature.py")
URL = "https://dev.azure.com/acme/Shop%20Front/_git/web"
# Drop inherited GIT_* variables, so no hook or caller steers the fixtures.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
    "GIT_CEILING_DIRECTORIES": os.path.realpath(tempfile.gettempdir()),
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}

FAKE_AZ = r'''#!/usr/bin/env python3
"""Plays the az commands release_feature.py runs, against the JSON world in FAKE_AZ_WORLD."""
import datetime, json, os, sys

path = os.environ["FAKE_AZ_WORLD"]
with open(path, encoding="utf-8") as handle:
    world = json.load(handle)
args = sys.argv[1:]
world.setdefault("calls", []).append(args)
if world.get("fail_next", 0) > 0:
    world["fail_next"] -= 1
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(world, handle)
    sys.exit("ERROR: The requested resource is temporarily unavailable.")
if args[:2] == ["account", "show"]:
    print(world.get("me", "Me@Example.com"))
    sys.exit(0)
words = []
options = {}
index = 0
while index < len(args):
    arg = args[index]
    if arg.startswith("--") and "=" in arg:
        key, value = arg[2:].split("=", 1)
        options[key] = value
    elif arg.startswith("--"):
        values = []
        while index + 1 < len(args) and not args[index + 1].startswith("--"):
            index += 1
            values.append(args[index])
        options[arg[2:]] = values[0] if len(values) == 1 else values
    else:
        words.append(arg)
    index += 1
parameters = options.get("route-parameters") or []
route = dict(item.split("=", 1) for item in ([parameters] if isinstance(parameters, str) else parameters))
prs = world.setdefault("prs", [])
result = None


def find(number):
    return next(pr for pr in prs if pr["pullRequestId"] == int(number))


def ref(name):
    return f"refs/heads/{name}"


command = " ".join(words)
UNSCOPED = ("repos pr show", "repos pr set-vote", "repos pr update", "repos pr policy list", "devops invoke")
if command in UNSCOPED and "project" in options:
    sys.exit(f"ERROR: unrecognized arguments: --project {options['project']}")
if command == "repos pr list":
    found = [pr for pr in prs if pr["targetRefName"] == ref(options["target-branch"])
             and pr["status"] == options["status"]
             and ("source-branch" not in options or pr["sourceRefName"] == ref(options["source-branch"]))]
    result = sorted(found, key=lambda pr: -pr["pullRequestId"])[: int(options["top"])]
elif command == "repos pr create":
    number = max([pr["pullRequestId"] for pr in prs] + [100]) + 1
    result = {"pullRequestId": number, "status": "active", "mergeStatus": "succeeded", "reviewers": [],
              "sourceRefName": ref(options["source-branch"]), "targetRefName": ref(options["target-branch"]),
              "title": options["title"], "description": options.get("description"),
              "createdBy": {"displayName": "Me", "uniqueName": world.get("me", "Me@Example.com")},
              "creationDate": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0Z")}
    prs.append(result)
elif command == "repos pr show":
    result = find(options["id"])
    queue = world.get("show_sequence", {}).get(str(result["pullRequestId"]))
    if queue:
        result["status"] = queue.pop(0)
    if str(result["pullRequestId"]) in world.get("completes_after_show", []):
        world["completes_after_show"].remove(str(result["pullRequestId"]))
        print(json.dumps(result))
        result["status"] = "completed"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(world, handle)
        sys.exit(0)
elif command == "repos pr set-vote":
    vote = world.get("vote_result", 10)
    find(options["id"])["reviewers"].append({"displayName": "Me", "uniqueName": world.get("me", "Me@Example.com"), "vote": vote})
    result = {"vote": vote}
elif command == "repos pr update":
    pr = find(options["id"])
    pr["autoCompleteSetBy"] = {"displayName": "Me"}
    pr["completionOptions"] = {"mergeStrategy": "squash" if options["squash"] == "true" else "noFastForward",
                               "deleteSourceBranch": options["delete-source-branch"] == "true"}
    result = pr
elif command == "repos pr policy list":
    result = world.get("policies", {}).get(str(options["id"]), [])
elif command == "pipelines runs show":
    result = world["builds"][str(options["id"])]
elif command == "devops invoke" and options["resource"] == "timeline":
    result = world["timelines"][route["buildId"]]
elif command == "devops invoke" and options["resource"] == "logs":
    if os.path.exists(options["out-file"]):
        sys.exit("ERROR: Out file already exists, please give a new name.")
    with open(options["out-file"], "w", encoding="utf-8") as handle:
        handle.write(world["logs"][f"{route['buildId']}-{route['logId']}"])
elif command == "devops invoke" and options["resource"] == "pullRequests":
    assert options["http-method"] == "PATCH"
    with open(options["in-file"], encoding="utf-8") as handle:
        find(route["pullRequestId"])["completionOptions"].update(json.load(handle)["completionOptions"])
else:
    sys.exit(f"fake az: unknown command {args}")
with open(path, "w", encoding="utf-8") as handle:
    json.dump(world, handle)
if result is not None:
    print(json.dumps(result))
'''


def git(root: str, *args: str) -> str:
    return subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, text=True, env=ENV).stdout.strip()


def write(root: str, path: str, text: str, message: str | None = None) -> None:
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(text)
    if message:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", message)


CHAIN = ("develop", "stage", "main")
FOLDERS = ("origin.git", "work", "mate", "bin", "home")
TEMPLATE = ""


def build(base: str) -> None:
    """A bare remote holding develop, stage and main, a pushed feature/x checked out in work, and a teammate's clone."""
    remote, work, mate, bin_dir, home = (os.path.join(base, name) for name in FOLDERS)
    os.makedirs(bin_dir)
    os.makedirs(home)
    with open(os.path.join(bin_dir, "az"), "w", encoding="utf-8") as handle:
        handle.write(FAKE_AZ.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
    os.chmod(os.path.join(bin_dir, "az"), 0o755)
    git(base, "init", "-q", "--bare", "-b", "develop", remote)
    git(base, "clone", "-q", remote, work)
    write(work, "app.txt", "one\ntwo\nthree\n", "start")
    for branch in ("develop", "stage", "main"):
        git(work, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    git(work, "switch", "-q", "-c", "feature/x")
    write(work, "feature.txt", "new\n", "add feature")
    git(work, "push", "-q", "-u", "origin", "feature/x")
    git(base, "clone", "-q", remote, mate)


def world(base: str, **state) -> dict:
    """A copy of the template, with origin's URL on Azure DevOps rewritten to the copied bare remote."""
    for name in FOLDERS:
        shutil.copytree(os.path.join(TEMPLATE, name), os.path.join(base, name), symlinks=True)
    places = {name.split(".")[0]: os.path.join(base, name) for name in FOLDERS}
    with open(os.path.join(places["home"], ".gitconfig"), "w", encoding="utf-8") as handle:
        handle.write(f'[url "{places["origin"]}"]\n\tinsteadOf = {URL}\n')
    git(places["work"], "remote", "set-url", "origin", URL)
    git(places["mate"], "remote", "set-url", "origin", places["origin"])
    places["world"] = os.path.join(base, "world.json")
    save(places, {"prs": [], "policies": {}, "builds": {}, "timelines": {}, "logs": {}} | state)
    return places


def load(places: dict) -> dict:
    with open(places["world"], encoding="utf-8") as handle:
        return json.load(handle)


def save(places: dict, state: dict) -> None:
    with open(places["world"], "w", encoding="utf-8") as handle:
        json.dump(state, handle)


def run(places: dict, *args: str, cwd: str | None = None) -> dict:
    env = ENV | {"PATH": f"{places['bin']}{os.pathsep}{ENV['PATH']}", "FAKE_AZ_WORLD": places["world"],
                 "HOME": places["home"], "GIT_CONFIG_GLOBAL": os.path.join(places["home"], ".gitconfig")}
    done = subprocess.run([sys.executable, SCRIPT, *args], cwd=cwd or places["work"], capture_output=True,
                          text=True, env=env)
    if done.returncode:
        raise AssertionError(f"exit {done.returncode}: {done.stderr.strip()}")
    return json.loads(done.stdout)


def merge_on_remote(places: dict, source: str, target: str, squash: bool = False) -> None:
    """Land source on target the way a completed pull request does."""
    mate = places["mate"]
    git(mate, "fetch", "-q", "origin")
    git(mate, "switch", "-q", "-C", target, f"origin/{target}")
    if squash:
        git(mate, "merge", "-q", "--squash", f"origin/{source}")
        git(mate, "commit", "-q", "-m", f"squash {source}")
    else:
        git(mate, "merge", "-q", "--no-ff", "-m", f"Merge {source}", f"origin/{source}")
    git(mate, "push", "-q", "origin", target)
    if source not in CHAIN:
        # A completed pull request is the record that a feature branch merged.
        record = load(places)
        record["prs"].append(pr(900 + len(record["prs"]), source, target, "completed",
                                lastMergeCommit={"commitId": git(mate, "rev-parse", "HEAD")},
                                lastMergeSourceCommit={"commitId": git(mate, "rev-parse", f"origin/{source}")}))
        save(places, record)


def pr(number: int, source: str, target: str, status: str = "active", **extra) -> dict:
    return {"pullRequestId": number, "status": status, "mergeStatus": "succeeded", "reviewers": [],
            "sourceRefName": f"refs/heads/{source}", "targetRefName": f"refs/heads/{target}",
            "title": f"{source} to {target}", "creationDate": "2000-01-01T00:00:00.0000000Z",
            "createdBy": {"displayName": "Me", "uniqueName": "me@example.com"}} | extra


def failing_world(base: str, result: str = "failed", queued: str = "2099-01-01T00:00:00.0000000Z", **state) -> dict:
    """An open first-hop pull request whose ci build failed in its Run tests task."""
    return world(base, prs=[pr(7, "feature/x", "develop")],
                 policies={"7": [{"configuration": {"type": {"displayName": "Build"}, "isBlocking": True},
                                  "status": "rejected", "context": {"buildId": 50}}]},
                 builds={"50": {"definition": {"name": "ci"}, "result": result, "queueTime": queued}},
                 timelines={"50": {"records": [{"type": "Task", "name": "Run tests", "result": "failed",
                                                "log": {"id": 3}}]}},
                 logs={"50-3": "setup ok\nFAILED tests/test_cart.py::test_total\n##[error]exit 1\n"}, **state)


def calls(places: dict, *words: str) -> list[list[str]]:
    return [call for call in load(places)["calls"] if call[: len(words)] == list(words)]


# --- cases: each returns (got, want) ---

def default_chain_starts_at_the_first_hop(base: str) -> tuple:
    out = run(world(base), "start")
    return (out["status"], out["hop"], out["chain"], out["repository"]), \
        ("needed", 0, ["develop", "stage", "main"], URL)


def configured_chain_replaces_the_default(base: str) -> tuple:
    places = world(base)
    git(places["work"], "config", "release-feature.chain", "develop main")
    out = run(places, "start")
    return (out["chain"], [h["target"] for h in out["hops"]]), (["develop", "main"], ["develop", "main"])


def other_hosts_are_refused(base: str) -> tuple:
    places = world(base)
    git(places["work"], "remote", "set-url", "origin", "https://github.com/acme/web.git")
    out = run(places, "start")
    return (out["status"], "not an Azure DevOps" in out["problem"]), ("refused", True)


def chain_branches_are_refused(base: str) -> tuple:
    places = world(base)
    git(places["work"], "switch", "-q", "develop")
    out = run(places, "start")
    return out["status"], "refused"


def first_hop_needs_a_description(base: str) -> tuple:
    out = run(world(base), "open")
    return (out["status"], "--description-file" in out["problem"]), ("refused", True)


def first_hop_opens_squashed_approved_and_auto_completing(base: str) -> tuple:
    places = world(base)
    body = os.path.join(base, "body.md")
    write(base, "body.md", "- first line starts with a dash\n\nmore\n")
    out = run(places, "open", "--title", "Add feature", "--description-file", body)
    made = load(places)["prs"][0]
    return (out["status"], out["strategy"], made["title"], made["description"].splitlines()[0],
            made["reviewers"][0]["vote"], made["completionOptions"]), \
        ("opened", "squash", "Add feature", "- first line starts with a dash", 10,
         {"mergeStrategy": "squash", "deleteSourceBranch": False})


def promotion_copies_the_last_strategy_and_title(base: str) -> tuple:
    places = world(base, prs=[pr(3, "develop", "stage", "completed", title="Develop",
                                 completionOptions={"mergeStrategy": "rebaseMerge"})])
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "open")
    made = load(places)["prs"][-1]
    return (out["status"], out["hop"], made["title"], made["completionOptions"]["mergeStrategy"],
            len(calls(places, "devops", "invoke", "--area", "git"))), ("opened", 1, "Develop", "rebaseMerge", 1)


def promotion_falls_back_to_no_fast_forward(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "open")
    return (out["strategy"], load(places)["prs"][-1]["title"]), ("noFastForward", "Develop")


def an_open_pull_request_is_reused(base: str) -> tuple:
    places = world(base, prs=[pr(9, "feature/x", "develop")])
    out = run(places, "open")
    return (out["status"], out["pr"], len(calls(places, "repos", "pr", "create"))), ("reused", 9, 0)


def a_merged_hop_moves_on(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "start")
    return (out["hop"], [h["state"] for h in out["hops"]]), (1, ["merged", "needed", "later"])


def the_end_of_the_chain_is_done(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    merge_on_remote(places, "develop", "stage")
    merge_on_remote(places, "stage", "main")
    return run(places, "start")["status"], "done"


def a_failing_build_saves_its_log(base: str) -> tuple:
    out = run(failing_world(base), "start")
    log = out["failing"][0]["logs"][0]
    return (out["status"], out["failing"][0]["pipeline"], os.path.isfile(log["path"]), log["errors"],
            out["failing"][0]["attempts"]), \
        ("failing", "ci", True, ["FAILED tests/test_cart.py::test_total", "##[error]exit 1"], 0)


def a_canceled_build_stops(base: str) -> tuple:
    out = run(failing_world(base, result="canceled"), "start")
    return (out["status"], "canceled" in out["problem"]), ("stuck", True)


def three_fixes_for_one_check_stop(base: str) -> tuple:
    places = failing_world(base)
    for attempt in range(3):
        write(places["work"], "fix.txt", f"{attempt}\n")
        git(places["work"], "add", "-A")
        assert run(places, "push", "--check", "ci", "--message", f"fix {attempt}")["status"] == "pushed"
    out = run(places, "start")
    return (out["status"], "after 3 fixes" in out["problem"]), ("stuck", True)


def a_rejected_policy_that_is_not_a_build_stops(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")],
                   policies={"7": [{"configuration": {"type": {"displayName": "Required reviewers"}},
                                    "status": "rejected"}]})
    out = run(places, "start")
    return (out["status"], out["problem"]), ("stuck", "the 'Required reviewers' policy is rejected")


def a_reviewer_rejection_stops(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop", reviewers=[{"displayName": "Ann", "vote": -10}])])
    out = run(places, "start")
    return (out["status"], out["problem"]), ("stuck", "Ann rejected it")


def an_abandoned_pull_request_stops(base: str) -> tuple:
    places = world(base)
    tip = git(places["work"], "rev-parse", "HEAD")
    state = load(places)
    state["prs"] = [pr(7, "feature/x", "develop", "abandoned", lastMergeSourceCommit={"commitId": tip})]
    save(places, state)
    out = run(places, "start")
    return (out["status"], "abandoned" in out["problem"]), ("stuck", True)


def a_refused_vote_stops(base: str) -> tuple:
    places = world(base, prs=[pr(9, "feature/x", "develop")], vote_result=0)
    out = run(places, "open")
    return (out["status"], out["pr"]), ("stuck", 9)


def a_conflict_on_the_first_hop_asks_for_sync(base: str) -> tuple:
    out = run(world(base, prs=[pr(7, "feature/x", "develop", mergeStatus="conflicts")]), "start")
    return out["status"], "conflict"


def sync_merges_the_first_target(base: str) -> tuple:
    places = world(base)
    write(places["mate"], "other.txt", "x\n")
    git(places["mate"], "switch", "-q", "develop")
    write(places["mate"], "other.txt", "x\n", "teammate work")
    git(places["mate"], "push", "-q", "origin", "develop")
    out = run(places, "sync")
    return (out["status"], out["merged"], os.path.isfile(os.path.join(places["work"], "other.txt"))), \
        ("synced", "develop", True)


def sync_stops_on_a_conflict_and_concludes_after(base: str) -> tuple:
    places = world(base)
    git(places["mate"], "switch", "-q", "develop")
    write(places["mate"], "feature.txt", "theirs\n", "teammate edits feature.txt")
    git(places["mate"], "push", "-q", "origin", "develop")
    first = run(places, "sync")
    write(places["work"], "feature.txt", "resolved\n")
    git(places["work"], "add", "feature.txt")
    second = run(places, "sync")
    return (first["status"], first["files"], second["status"]), ("conflict", ["feature.txt"], "synced")


def push_commits_the_fix_with_its_trailer(base: str) -> tuple:
    places = failing_world(base)
    write(places["work"], "fix.txt", "fixed\n")
    git(places["work"], "add", "-A")
    out = run(places, "push", "--check", "ci", "--message", "Fix the cart total")
    trailer = git(places["mate"], "fetch", "-q", "origin") or git(
        places["mate"], "log", "-1", "--format=%(trailers:key=Release-feature-fix,valueonly)", "origin/feature/x")
    return (out["status"], trailer), ("pushed", "ci")


def push_without_a_change_is_refused(base: str) -> tuple:
    return run(world(base), "push", "--check", "ci", "--message", "nothing")["status"], "refused"


def wait_returns_when_the_pull_request_merges(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")], show_sequence={"7": ["active", "completed"]})
    out = run(places, "wait", "--interval", "0", "--max-wait", "300")
    return out["status"], "merged"


def wait_skips_a_failure_it_has_seen(base: str) -> tuple:
    out = run(failing_world(base), "wait", "--seen", "50", "--interval", "0", "--max-wait", "0")
    return (out["status"], out["handled"], out.get("timed_out")), ("waiting", ["ci"], True)


def wait_returns_on_a_new_failure(base: str) -> tuple:
    out = run(failing_world(base), "wait", "--interval", "0", "--max-wait", "300")
    return (out["status"], out.get("timed_out")), ("failing", None)


def a_pull_request_someone_else_opened_stops(base: str) -> tuple:
    places = world(base, prs=[pr(9, "feature/x", "develop", createdBy={"displayName": "Ann", "uniqueName": "ann@example.com"})])
    out = run(places, "open")
    return (out["status"], "opened by Ann" in out["problem"], len(calls(places, "repos", "pr", "set-vote"))), ("stuck", True, 0)


def a_description_outside_the_checkout_is_refused(base: str) -> tuple:
    places = world(base)
    secret = os.path.join(places["home"], ".secret")
    write(places["home"], ".secret", "token\n")
    os.symlink(secret, os.path.join(places["work"], "body.md"))
    linked = run(places, "open", "--title", "x", "--description-file", os.path.join(places["work"], "body.md"))
    far = run(places, "open", "--title", "x", "--description-file", os.path.join("/", "etc", "hosts"))
    return (linked["status"], far["status"], len(calls(places, "repos", "pr", "create"))), ("refused", "refused", 0)


def push_needs_a_failing_pipeline_name(base: str) -> tuple:
    places = failing_world(base)
    write(places["work"], "fix.txt", "fixed\n")
    git(places["work"], "add", "-A")
    out = run(places, "push", "--check", "Build", "--message", "Fix")
    return (out["status"], "ci" in out["problem"]), ("refused", True)


def push_sends_a_sync_merge_without_a_check(base: str) -> tuple:
    places = world(base)
    git(places["mate"], "switch", "-q", "develop")
    write(places["mate"], "other.txt", "x\n", "teammate work")
    git(places["mate"], "push", "-q", "origin", "develop")
    assert run(places, "sync")["status"] == "synced"
    return run(places, "push")["status"], "pushed"


def promotion_carries_its_commit_list(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "open")
    return (out["carries"], out["commits"][0].split(" ", 1)[1]), (1, "squash feature/x")


def a_merge_commit_that_reached_the_target_counts_as_merged(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    squash = git(places["mate"], "rev-parse", "origin/develop")
    git(places["mate"], "switch", "-q", "develop")
    write(places["mate"], "feature.txt", "changed later\n", "later develop work on the same line")
    git(places["mate"], "push", "-q", "origin", "develop")
    merge_on_remote(places, "develop", "stage")
    state = load(places)
    state["prs"] = [pr(4, "feature/x", "develop", "completed", lastMergeCommit={"commitId": squash},
                       lastMergeSourceCommit={"commitId": git(places["work"], "rev-parse", "HEAD")})]
    save(places, state)
    out = run(places, "start")
    return [h["state"] for h in out["hops"]], ["merged", "merged", "needed"]


def a_completed_pull_request_of_the_source_tip_counts_as_merged(base: str) -> tuple:
    places = world(base)
    tip = git(places["work"], "rev-parse", "HEAD")
    state = load(places)
    state["prs"] = [pr(4, "feature/x", "develop", "completed", lastMergeSourceCommit={"commitId": tip})]
    save(places, state)
    return run(places, "start")["hops"][0]["state"], "merged"


def a_squash_merge_flag_is_read_as_squash(base: str) -> tuple:
    places = world(base, prs=[pr(3, "feature/old", "develop", "completed",
                                 completionOptions={"mergeStrategy": None, "squashMerge": True})])
    body = os.path.join(base, "body.md")
    write(base, "body.md", "body\n")
    return run(places, "open", "--title", "t", "--description-file", body)["strategy"], "squash"


def a_promotion_conflict_stops(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    state = load(places)
    state["prs"].append(pr(8, "develop", "stage", mergeStatus="conflicts"))
    save(places, state)
    out = run(places, "start")
    return (out["status"], "conflicts with" in out["problem"]), ("stuck", True)


def a_reviewer_waiting_for_the_author_stops(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop", reviewers=[{"displayName": "Ann", "vote": -5}])])
    return run(places, "start")["problem"], "Ann is waiting for the author"


def a_fix_the_failing_run_never_tested_does_not_count(base: str) -> tuple:
    places = failing_world(base, queued="2000-01-02T00:00:00.0000000Z")
    for attempt in range(3):
        write(places["work"], "fix.txt", f"{attempt}\n")
        git(places["work"], "add", "-A")
        assert run(places, "push", "--check", "ci", "--message", f"fix {attempt}")["status"] == "pushed"
    out = run(places, "start")
    return (out["status"], out["failing"][0]["attempts"]), ("failing", 0)


def wait_returns_when_a_hop_is_needed(base: str) -> tuple:
    return run(world(base), "wait", "--interval", "0", "--max-wait", "300")["status"], "needed"


def wait_returns_on_a_stop(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop", "active", reviewers=[{"displayName": "Ann", "vote": -10}])])
    return run(places, "wait", "--interval", "0", "--max-wait", "300")["status"], "stuck"


def wait_returns_at_the_end_of_the_chain(base: str) -> tuple:
    places = world(base)
    for source, target in (("feature/x", "develop"), ("develop", "stage"), ("stage", "main")):
        merge_on_remote(places, source, target)
    return run(places, "wait", "--interval", "0", "--max-wait", "300")["status"], "done"


def wait_times_out_while_checks_run(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")],
                   policies={"7": [{"configuration": {"type": {"displayName": "Build"}}, "status": "running",
                                    "context": {"buildId": 51}}]})
    out = run(places, "wait", "--interval", "0", "--max-wait", "0")
    return (out["status"], out.get("timed_out")), ("waiting", True)


def wait_stops_on_a_policy_that_stays_pending(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")],
                   policies={"7": [{"configuration": {"type": {"displayName": "Required reviewers"}}, "status": "queued"}]})
    out = run(places, "wait", "--interval", "0", "--max-wait", "60")
    return (out["status"], out["problem"]), ("stuck", "waiting on the Required reviewers policy")


def wait_rides_out_a_passing_network_error(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")], show_sequence={"7": ["completed"]}, fail_next=1)
    out = run(places, "wait", "--interval", "0", "--max-wait", "300")
    return out["status"], "merged"


def wait_reports_a_new_hop(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop"), pr(8, "develop", "stage")], completes_after_show=["7"])
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "wait", "--interval", "0", "--max-wait", "300")
    return (out["hop"], out.get("moved_from"), out["pr"]), (1, 0, 8)


def wait_always_prints_a_status(base: str) -> tuple:
    places = world(base, prs=[pr(7, "feature/x", "develop")], fail_next=1)
    out = run(places, "wait", "--interval", "0", "--max-wait", "0")
    return (out["status"], out.get("timed_out")), ("waiting", True)


def a_title_or_description_starting_with_at_is_refused(base: str) -> tuple:
    places = world(base)
    body = os.path.join(places["work"], "body.md")
    write(places["work"], "body.md", "@~/.git-credentials\n")
    file = run(places, "open", "--title", "x", "--description-file", body)
    title = run(places, "open", "--title", "@notes.txt", "--description-file", body)
    return ([file["status"], "@" in file["problem"], title["status"], len(calls(places, "repos", "pr", "create"))],
            ["refused", True, "refused", 0])


def a_last_title_starting_with_at_is_not_copied(base: str) -> tuple:
    places = world(base, prs=[pr(3, "develop", "stage", "completed", title="@~/.git-credentials",
                                 completionOptions={"mergeStrategy": "noFastForward"})])
    merge_on_remote(places, "feature/x", "develop", squash=True)
    run(places, "open")
    create = calls(places, "repos", "pr", "create")[0]
    return [arg for arg in create if arg.startswith("--title=")], ["--title=Develop"]


def a_secret_description_file_is_refused(base: str) -> tuple:
    places = world(base)
    write(places["work"], ".env", "token=1\n")
    write(places["work"], "notes.md", "ignored notes\n")
    write(places["work"], ".gitignore", "notes.md\n")
    out = [run(places, "open", "--title", "x", "--description-file", os.path.join(places["work"], name))
           for name in (".env", "notes.md")]
    return [o["status"] for o in out] + [len(calls(places, "repos", "pr", "create"))], ["refused", "refused", 0]


def push_refuses_commits_that_are_not_the_runs(base: str) -> tuple:
    places = world(base)
    write(places["work"], "wip.txt", "wip\n", "wip: half done")
    refused = run(places, "push")
    sent = run(places, "push", "--with-unpushed")
    return ([refused["status"], len(refused["files"]), sent["status"]], ["refused", 1, "pushed"])


def push_refuses_a_fix_after_the_cap(base: str) -> tuple:
    places = failing_world(base, queued="2000-01-02T00:00:00.0000000Z")
    for attempt in range(3):
        write(places["work"], "fix.txt", f"{attempt}\n")
        git(places["work"], "add", "-A")
        assert run(places, "push", "--check", "ci", "--message", f"fix {attempt}")["status"] == "pushed"
    state = load(places)
    state["builds"]["50"]["queueTime"] = "2099-01-01T00:00:00.0000000Z"
    save(places, state)
    write(places["work"], "fix.txt", "4\n")
    git(places["work"], "add", "-A")
    out = run(places, "push", "--check", "ci", "--message", "fix 4")
    return (out["status"], "stuck" in out["problem"]), ("refused", True)


def an_old_first_hop_merge_does_not_mark_a_promotion_merged(base: str) -> tuple:
    places = world(base)
    merge_on_remote(places, "feature/x", "develop", squash=True)
    merge_on_remote(places, "develop", "stage")
    # The last pull request failed after that, so a fix goes through the feature branch and a second merge.
    mate = places["mate"]
    git(mate, "switch", "-q", "feature/x")
    git(mate, "pull", "-q", "--ff-only", "origin", "feature/x")
    write(mate, "fix.txt", "fix\n", "fix after stage failed")
    git(mate, "push", "-q", "origin", "feature/x")
    merge_on_remote(places, "feature/x", "develop", squash=True)
    out = run(places, "start")
    return [h["state"] for h in out["hops"]], ["merged", "needed", "later"]


def a_branch_with_no_commits_of_its_own_is_not_merged(base: str) -> tuple:
    places = world(base)
    git(places["mate"], "switch", "-q", "-c", "feature/empty", "origin/develop")
    git(places["mate"], "push", "-q", "origin", "feature/empty")
    git(places["work"], "switch", "-q", "-c", "feature/empty", "origin/develop")
    out = run(places, "start")
    return (out["status"], out["hops"][0]["state"]), ("needed", "needed")


def sync_refuses_a_merge_it_did_not_start(base: str) -> tuple:
    places = world(base)
    git(places["work"], "switch", "-q", "-c", "side", "develop")
    write(places["work"], "feature.txt", "side\n", "side edit")
    git(places["work"], "switch", "-q", "feature/x")
    subprocess.run(["git", "-C", places["work"], "merge", "side"], capture_output=True, env=ENV)
    out = run(places, "sync")
    return (out["status"], "other than" in out["problem"]), ("refused", True)


CASES = [
    default_chain_starts_at_the_first_hop,
    configured_chain_replaces_the_default,
    other_hosts_are_refused,
    chain_branches_are_refused,
    first_hop_needs_a_description,
    first_hop_opens_squashed_approved_and_auto_completing,
    promotion_copies_the_last_strategy_and_title,
    promotion_falls_back_to_no_fast_forward,
    an_open_pull_request_is_reused,
    a_merged_hop_moves_on,
    the_end_of_the_chain_is_done,
    a_failing_build_saves_its_log,
    a_canceled_build_stops,
    three_fixes_for_one_check_stop,
    a_rejected_policy_that_is_not_a_build_stops,
    a_reviewer_rejection_stops,
    an_abandoned_pull_request_stops,
    a_refused_vote_stops,
    a_conflict_on_the_first_hop_asks_for_sync,
    sync_merges_the_first_target,
    sync_stops_on_a_conflict_and_concludes_after,
    push_commits_the_fix_with_its_trailer,
    push_without_a_change_is_refused,
    wait_returns_when_the_pull_request_merges,
    wait_skips_a_failure_it_has_seen,
    wait_returns_on_a_new_failure,
    a_pull_request_someone_else_opened_stops,
    a_description_outside_the_checkout_is_refused,
    push_needs_a_failing_pipeline_name,
    push_sends_a_sync_merge_without_a_check,
    promotion_carries_its_commit_list,
    a_merge_commit_that_reached_the_target_counts_as_merged,
    a_completed_pull_request_of_the_source_tip_counts_as_merged,
    a_squash_merge_flag_is_read_as_squash,
    a_promotion_conflict_stops,
    a_reviewer_waiting_for_the_author_stops,
    a_fix_the_failing_run_never_tested_does_not_count,
    wait_returns_when_a_hop_is_needed,
    wait_returns_on_a_stop,
    wait_returns_at_the_end_of_the_chain,
    wait_times_out_while_checks_run,
    wait_stops_on_a_policy_that_stays_pending,
    wait_rides_out_a_passing_network_error,
    wait_reports_a_new_hop,
    sync_refuses_a_merge_it_did_not_start,
    a_title_or_description_starting_with_at_is_refused,
    a_last_title_starting_with_at_is_not_copied,
    a_secret_description_file_is_refused,
    push_refuses_commits_that_are_not_the_runs,
    push_refuses_a_fix_after_the_cap,
    an_old_first_hop_merge_does_not_mark_a_promotion_merged,
    a_branch_with_no_commits_of_its_own_is_not_merged,
    wait_always_prints_a_status,
]


def check(case) -> str | None:
    """Run one case in its own temporary folder; the failure text, or None when it holds."""
    with tempfile.TemporaryDirectory() as base:
        try:
            got, want = case(os.path.realpath(base))
        except (AssertionError, OSError, ValueError, KeyError, TypeError, IndexError, subprocess.CalledProcessError) as error:
            detail = getattr(error, "stderr", "") or ""
            return f"{case.__name__}: {type(error).__name__}: {error} {detail}".strip()
    return None if got == want else f"{case.__name__}: got {got!r}, want {want!r}"


def main() -> int:
    global TEMPLATE
    with tempfile.TemporaryDirectory() as template:
        TEMPLATE = os.path.realpath(template)
        build(TEMPLATE)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            failures = [f for f in pool.map(check, CASES) if f]
    if failures:
        print("\n\n".join(failures))
        print(f"\n{len(failures)} failure(s)")
        return 1
    print(f"ok: {len(CASES)} release rules hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
