"""Shared helpers for the herdr-worktree-agents scripts."""

import json
import os
import subprocess
import time

STATE_ROOT = os.path.join(
    os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
    "herdr-agents",
    "runs",
)
MARKER_DIR = ".herdr-agent"  # inside each worktree; git-excluded
CONFIG_PATH = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "herdr-worktree-agents",
    "config.toml",
)


def agent_tab_open(meta):
    """True while the agent's tab is still open. IDs are only unique within one
    herdr session, so also confirm the agent's pane sits in its worktree."""
    if meta.get("layout", "workspace") == "tab":
        pane = herdr("pane", "get", meta["pane_id"], check=False)
        if "error" in pane:
            return False
        cwd = pane.get("pane", {}).get("cwd")
        if not cwd:
            return True  # can't tell; err on the side of keeping it
    else:
        ws = herdr("workspace", "get", meta["workspace_id"], check=False)
        if "error" in ws:
            return False
        panes = herdr("pane", "list", "--workspace", meta["workspace_id"], check=False)
        if "error" in panes:
            return True
        cwds = [p.get("cwd") or "" for p in panes.get("panes", [])]
        return any(_inside(c, meta["worktree_path"]) for c in cwds)
    return _inside(cwd, meta["worktree_path"])


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def close_agent_tab(meta, check=True):
    """Close the agent's tab (layout "tab") or its whole workspace (layout "workspace")."""
    if meta.get("layout", "workspace") == "tab":
        return herdr("tab", "close", meta["tab_id"], check=check)
    return herdr("workspace", "close", meta["workspace_id"], check=check)


def load_config():
    """The user's config file as a dict; empty if missing or Python < 3.11."""
    if not os.path.exists(CONFIG_PATH):
        return {}
    try:
        import tomllib
    except ImportError:  # Python < 3.11
        return {}
    with open(CONFIG_PATH, "rb") as f:
        return tomllib.load(f)


class HerdrError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def herdr(*args, check=True):
    """Run a herdr CLI command and return its parsed JSON result."""
    proc = subprocess.run(["herdr", *args], capture_output=True, text=True)
    out = proc.stdout.strip() or proc.stderr.strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        if check and proc.returncode != 0:
            raise HerdrError("cli_error", out)
        return {"raw": out}
    if "error" in data:
        if check:
            raise HerdrError(data["error"].get("code"), data["error"].get("message"))
        return data
    return data.get("result", data)


def git(cwd, *args, check=True):
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def run_dir(run_id):
    path = os.path.join(STATE_ROOT, run_id)
    os.makedirs(path, exist_ok=True)
    return path


def meta_path(run_id, name):
    return os.path.join(run_dir(run_id), f"{name}.json")


def load_meta(run_id, name):
    with open(meta_path(run_id, name)) as f:
        return json.load(f)


def save_meta(meta):
    tmp = meta_path(meta["run_id"], meta["name"]) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp, meta_path(meta["run_id"], meta["name"]))


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")
