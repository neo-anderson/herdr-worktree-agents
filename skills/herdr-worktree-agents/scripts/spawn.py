#!/usr/bin/env python3
"""Start one coding agent in its own git worktree and herdr workspace or tab, then watch it.

Creates a git worktree and opens it as its own herdr workspace (layout
"workspace", the default, via `herdr worktree create`) or as a new tab in the
caller's workspace (layout "tab"),
starts the agent there, sends the task plus a completion contract, and launches
a detached watcher (watch.py) that closes the agent's tab after its whole chain
of work is finished and a grace countdown expires. The worktree is kept;
cleanup.py removes it once the user agrees.

Exit codes: 0 started, 2 usage error, 3 agent blocked at startup (resolve the
dialog with the user, then rerun with --continue), 4 the name is already used by
a live agent in this herdr session (nothing was created; pick another name),
1 other failure.

Agent names are unique per herdr session, not per run, so once an agent has
started, every herdr call targets its pane ID. A name can point at a different,
older agent; the pane ID cannot.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hwa_common import (  # noqa: E402
    MARKER_DIR,
    HerdrError,
    close_agent_tab,
    git,
    herdr,
    load_config,
    load_meta,
    now,
    run_dir,
    save_meta,
)
from watch import command_shells  # noqa: E402

# YOLO mode: start agents with their approval prompts (and, for Codex, the
# sandbox) turned off. Off by default. Enable per run with --yolo, or for every
# run with `yolo = true` in the config file. --no-yolo overrides the config.
PERMISSION_BYPASS = {
    "codex": "--dangerously-bypass-approvals-and-sandbox",
    "claude": "--dangerously-skip-permissions",
}

CONTRACT = """

---
Completion contract (required):
When your WHOLE task is finished, including every subagent, background agent,
and background command you started, and you have collected their results:
  1. Write your final report as Markdown to: {report}
  2. Then run: touch {done}
Do not create the done file while anything you started is still running. If you
start new work after creating it, delete it first and recreate it when finished.
About {grace} seconds after the done file exists and you are idle, this tab
closes and your session ends. Your worktree stays on disk until the user decides
to remove it.
"""


def fail(msg, code=1, **extra):
    print(json.dumps({"ok": False, "error": msg, **extra}, indent=2))
    sys.exit(code)


def ensure_excluded(repo):
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    exclude = os.path.join(common, "info", "exclude")
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    line = f"/{MARKER_DIR}/"
    existing = open(exclude).read() if os.path.exists(exclude) else ""
    if line not in existing.splitlines():
        with open(exclude, "a") as f:
            f.write(("" if existing.endswith("\n") or not existing else "\n") + line + "\n")


def resolve_base(repo, base, pr, remote):
    if pr:
        # GitHub-style pull request refs.
        git(repo, "fetch", "--quiet", remote, f"pull/{pr}/head")
        return git(repo, "rev-parse", "FETCH_HEAD")
    return git(repo, "rev-parse", "--verify", f"{base or 'HEAD'}^{{commit}}")


def agent_status(target):
    """Status of the agent in a pane (pass the pane ID), or None if there is none."""
    try:
        return herdr("agent", "get", target)["agent"]["agent_status"]
    except HerdrError:
        return None


def name_holder(name):
    """Pane ID of the live agent that already uses this name, or None."""
    try:
        return herdr("agent", "get", name)["agent"]["pane_id"]
    except HerdrError:
        return None


def start_agent(meta, start):
    """Start the agent, retrying once if the first attempt fails for a reason
    other than a startup dialog (for example, a transient herdr error)."""
    try:
        herdr(*start)
        return
    except HerdrError as e:
        if e.code == "agent_not_ready":
            raise
        meta.setdefault("start_errors", []).append(f"{e.code}: {e.message}")
        save_meta(meta)
    time.sleep(3)
    status = agent_status(meta["pane_id"])
    if status in ("idle", "done"):
        return  # it started after all; only the readiness check failed
    if status == "blocked":
        raise HerdrError("agent_not_ready", "agent is blocked during startup")
    if status is None:
        herdr(*start)  # the pane is still a plain shell: try once more
        return
    # The agent is present but neither ready nor blocked (e.g. still loading).
    herdr("agent", "wait", meta["pane_id"], "--until", "idle", "--until", "blocked",
          "--timeout", "30000")
    if agent_status(meta["pane_id"]) == "blocked":
        raise HerdrError("agent_not_ready", "agent is blocked during startup")


def undo_failed_start(meta, err):
    """No agent ever ran here, so the tab and worktree hold nothing of value.
    Close the tab and remove the fresh worktree and branch so the same spawn
    command can be rerun. Anything unexpected on disk is left in place."""
    meta["state"] = "start_failed"
    meta["start_error"] = f"{err.code}: {err.message}"
    close_agent_tab(meta, check=False)
    path, repo = meta["worktree_path"], meta["repo"]
    shutil.rmtree(os.path.join(path, MARKER_DIR), ignore_errors=True)
    if os.path.isdir(path) and not git(path, "status", "--porcelain", "--ignored", check=False):
        git(repo, "worktree", "remove", path, check=False)
    if not os.path.isdir(path):
        tip = git(repo, "rev-parse", "--verify", "--quiet", meta["branch"], check=False)
        if tip and tip == meta["start_commit"]:
            git(repo, "branch", "-D", meta["branch"], check=False)
    save_meta(meta)


def send_prompt_and_watch(meta):
    with open(meta["prompt_file"]) as f:
        task = f.read().strip()
    # Shells that exist before the task (e.g. MCP launchers) never count as work.
    meta["baseline_shells"] = sorted(command_shells(meta["pane_id"]))
    text = task + CONTRACT.format(
        report=meta["report_path"], done=meta["done_path"], grace=meta["grace"]
    )
    herdr("agent", "prompt", meta["pane_id"], text)
    # Confirm the agent picked the prompt up; not fatal if it was very fast.
    herdr("agent", "wait", meta["pane_id"], "--until", "working", "--until", "blocked",
          "--timeout", "20000", check=False)

    log = open(os.path.join(run_dir(meta["run_id"]), f"{meta['name']}.log"), "a")
    watcher = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch.py")
    proc = subprocess.Popen(
        [sys.executable, "-I", watcher, "--run", meta["run_id"], "--name", meta["name"]],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True, env=os.environ.copy(),
    )
    meta["watcher_pid"] = proc.pid
    meta["state"] = "running"
    meta["prompted_at"] = now()
    save_meta(meta)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True, help="run id shared by agents started together")
    ap.add_argument("--name", required=True, help="unique agent name, [a-z][a-z0-9_-]{0,31}")
    ap.add_argument("--continue", dest="cont", action="store_true",
                    help="after resolving a startup dialog: send the prompt and start watching")
    ap.add_argument("--repo", help="path to the main git checkout")
    ap.add_argument("--kind", help="herdr agent kind, e.g. claude, codex")
    ap.add_argument("--prompt-file", help="file holding the task for the agent")
    ap.add_argument("--base", help="git ref to branch from (default: repo HEAD)")
    ap.add_argument("--pr", help="GitHub PR number; branch from its head commit")
    ap.add_argument("--branch", help="worktree branch name (default herdr/<run>-<name>)")
    ap.add_argument("--grace", type=int, default=120, help="countdown seconds before cleanup")
    ap.add_argument("--remote", default="origin", help="git remote that --pr fetches from")
    yolo = ap.add_mutually_exclusive_group()
    yolo.add_argument("--yolo", dest="yolo", action="store_true", default=None,
                      help="start claude/codex with approval prompts turned off")
    yolo.add_argument("--no-yolo", dest="yolo", action="store_false",
                      help="keep normal approval prompts even if the config enables YOLO")
    ap.add_argument("agent_args", nargs="*", help="native agent args, after --")
    a = ap.parse_args()

    if os.environ.get("HERDR_ENV") != "1":
        fail("not running inside a herdr pane (HERDR_ENV != 1)", 2)
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", a.name):
        fail("name must match [a-z][a-z0-9_-]{0,31}", 2)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", a.run):
        fail("run id must match [A-Za-z0-9._-]{1,64}", 2)

    if a.cont:
        meta = load_meta(a.run, a.name)
        if meta.get("state") != "blocked_at_startup":
            fail("--continue only resumes an agent that was blocked at startup; "
                 f"this one is '{meta.get('state')}'", 2)
        status = agent_status(meta["pane_id"])
        if status is None:
            fail("no agent is running in its pane any more. Close its tab with "
                 f"`herdr tab close {meta['tab_id']}`, then spawn again "
                 "with a new name.", 1, tab_id=meta["tab_id"])
        if status == "blocked":
            fail("agent is still blocked; resolve the dialog first", 3, pane_id=meta["pane_id"])
        send_prompt_and_watch(meta)
        print(json.dumps({"ok": True, **meta}, indent=2))
        return

    for flag in ("repo", "kind", "prompt_file"):
        if not getattr(a, flag):
            fail(f"--{flag.replace('_', '-')} is required", 2)
    repo = git(os.path.abspath(os.path.expanduser(a.repo)), "rev-parse", "--show-toplevel")
    prompt_file = os.path.abspath(a.prompt_file)
    if not os.path.isfile(prompt_file):
        fail(f"prompt file not found: {prompt_file}", 2)

    # herdr names are unique across the whole session, so an agent from another
    # run can already hold this one. Check before creating anything.
    holder = name_holder(a.name)
    if holder:
        suggestion = f"{a.name}-{re.sub(r'[^a-z0-9_-]', '-', a.run.lower())}"[:32]
        fail(f"the name '{a.name}' is already used by a live agent in pane {holder}, "
             "possibly from another run. Nothing was created. Pick a name that includes "
             f"the run, e.g. '{suggestion}'.", 4, name_taken_by=holder, suggested_name=suggestion)

    base_sha = resolve_base(repo, a.base, a.pr, a.remote)
    branch = a.branch or f"herdr/{a.run}-{a.name}"
    ensure_excluded(repo)
    config = load_config()

    layout = config.get("layout", "workspace")
    if layout not in ("tab", "workspace"):
        fail(f"config layout must be \"tab\" or \"workspace\", not {layout!r}", 2)
    # Worktrees go under <root>/<repo>/<branch-slug>; the default root matches herdr's.
    root = os.environ.get("HWA_WORKTREE_ROOT") or config.get("worktree_root")
    path = os.path.join(os.path.abspath(os.path.expanduser(root or "~/.herdr/worktrees")),
                        os.path.basename(repo), branch.replace("/", "-"))

    if layout == "tab":
        # A new tab in the caller's workspace, opened in a plain git worktree.
        caller_ws = os.environ.get("HERDR_WORKSPACE_ID")
        if not caller_ws:
            fail("HERDR_WORKSPACE_ID is not set, so there is no workspace to add a tab to", 2)
        if os.path.exists(path):
            fail(f"worktree path already exists: {path}", 1)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        git(repo, "worktree", "add", "-b", branch, path, base_sha)
        try:
            res = herdr("tab", "create", "--workspace", caller_ws, "--cwd", path,
                        "--label", a.name, "--no-focus")
        except HerdrError:
            git(repo, "worktree", "remove", path, check=False)
            git(repo, "branch", "-D", branch, check=False)
            raise
        ws_id = res["tab"]["workspace_id"]
    else:
        create = ["worktree", "create", "--cwd", repo, "--branch", branch, "--base", base_sha,
                  "--label", a.name, "--no-focus"]
        if root:
            create += ["--path", path]
        res = herdr(*create)
        ws_id = res["workspace"]["workspace_id"]
        path = res["worktree"]["path"]
    meta = {
        "run_id": a.run, "name": a.name, "kind": a.kind, "repo": repo, "branch": branch,
        "base_sha": base_sha, "pr": a.pr, "worktree_path": path,
        "layout": layout, "workspace_id": ws_id, "tab_id": res["tab"]["tab_id"],
        "pane_id": res["root_pane"]["pane_id"], "grace": a.grace,
        "prompt_file": prompt_file,
        "report_path": os.path.join(path, MARKER_DIR, "report.md"),
        "done_path": os.path.join(path, MARKER_DIR, "done"),
        "saved_report": os.path.join(run_dir(a.run), f"{a.name}.md"),
        "start_commit": git(path, "rev-parse", "HEAD"),
        "created_at": now(), "state": "starting",
    }
    os.makedirs(os.path.join(path, MARKER_DIR), exist_ok=True)
    save_meta(meta)
    herdr("tab", "rename", meta["tab_id"], a.name, check=False)

    try:
        start = ["agent", "start", a.name, "--kind", a.kind, "--pane", meta["pane_id"],
                 "--timeout", "60000"]
        agent_args = list(a.agent_args)
        use_yolo = a.yolo if a.yolo is not None else bool(config.get("yolo", False))
        meta["yolo"] = use_yolo
        if use_yolo:
            flag = PERMISSION_BYPASS.get(a.kind)
            if flag and flag not in agent_args:
                agent_args.insert(0, flag)
        meta["agent_args"] = agent_args
        save_meta(meta)
        if agent_args:
            start += ["--", *agent_args]
        start_agent(meta, start)
    except HerdrError as e:
        if e.code == "agent_not_ready":
            meta["state"] = "blocked_at_startup"
            save_meta(meta)
            screen = herdr("agent", "read", meta["pane_id"], "--source", "visible", check=False)
            fail("agent is blocked at startup; show the user this dialog, resolve it with "
                 "`herdr agent send-keys`, then rerun with --continue", 3,
                 pane_id=meta["pane_id"], workspace_id=meta["workspace_id"],
                 screen=screen.get("raw", screen))
        undo_failed_start(meta, e)
        kept = os.path.isdir(meta["worktree_path"])
        fail(f"agent did not start ({e.code}: {e.message}). Its tab was closed"
             + ("; its worktree was kept because it is not empty." if kept else
                " and its unused worktree removed, so the same spawn command can be rerun."),
             1, state=meta["state"], worktree_kept=kept)

    send_prompt_and_watch(meta)
    print(json.dumps({"ok": True, **meta}, indent=2))


if __name__ == "__main__":
    main()
