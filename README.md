# herdr-worktree-agents

**Every agent gets its own paddock.** This skill gives each coding agent its own git worktree, opened as its own [herdr](https://github.com/herdrdev/herdr) workspace. When the agent's work is truly done, its workspace closes on its own, and your main agent asks you before deleting any worktrees.

It's an agent skill for herdr, the terminal multiplexer for coding agents. If you've used Orca's worker flow, where Claude or Codex runs in its own worktree and reports back, this is the same idea for herdr. Like Orca's Orchestrator V3, it closes each worker's workspace two minutes after the worker finishes, which frees the terminal and keeps your workspace tidy.

![A main Claude agent starts Sonnet and Codex reviewers in their own herdr workspaces. The Sonnet workspace counts down and closes, then the main agent sums up both reviews and asks whether to remove the worktrees.](docs/demo.gif)

**What it's good for:**

- **Bake-offs.** Give Claude and Codex the same task, then compare their approaches and keep the better branch.
- **Second-opinion reviews.** Have two models review the same PR, and let your main agent reconcile what they found.
- **Splitting a big change into smaller PRs.** One agent per slice, each on its own branch, so every slice becomes its own reviewable PR.
- **Parallel chores.** Fix a bug, write the missing tests, and update the docs at the same time without agents stepping on each other's files.
- **Safe experiments.** Try a refactor or a dependency upgrade in a throwaway worktree, and keep it only if it works.

Ask your agent for something like "review PR 42 with Claude and Codex, each in its own worktree." For each agent, the skill:

1. creates its own git worktree on its own branch,
2. opens that worktree as its own herdr workspace, which the sidebar shows as a branch under your repo,
3. starts the agent there and sends it the task,
4. watches it, and closes the workspace 2 minutes after the agent's whole chain of work is finished, including any subagents and background tasks,
5. at the end, asks you whether to remove the worktrees it created.

Agents never share files with each other or with your checkout. Nothing on disk is deleted without your yes.

```mermaid
flowchart TD
    ask(["You: review PR 42 with Claude and Codex"]) --> main["Main agent"]
    main -->|one per agent| wt["New worktree and branch,<br/>opened in its own herdr workspace"]
    wt --> work["Agent works, including<br/>subagents and background tasks"]
    work --> check{"Marked done, idle,<br/>and nothing running<br/>in the background?"}
    check -->|not yet| work
    check -->|yes| countdown["Label counts down 2:00"]
    countdown -->|agent starts working again| work
    countdown -->|time is up| close["Report saved, workspace closed,<br/>worktree kept"]
    close --> synth["Main agent sums up the findings"]
    synth --> q{"You: remove the worktrees?<br/>⚠️ warns about files that would be lost"}
    q -->|yes| rm["Worktrees removed;<br/>branches with commits kept"]
    q -->|no| keep["Everything stays on disk"]
```

## Install

```bash
npx skills add herdrdev/herdr                 # the herdr skill this one builds on
npx skills add neo-anderson/herdr-worktree-agents
```

The skill applies only when your agent is running inside a herdr pane (`HERDR_ENV=1`). By default it's used only when you ask for it, for example "review PR 42 with Claude and Codex, each in its own worktree." Otherwise your agent keeps the herdr skill's usual behavior of starting agents in split panes next to it.

To make it the default way your agent starts other agents through herdr, opt in:

```toml
# ~/.config/herdr-worktree-agents/config.toml
default_for_agents = true
```

### Workspaces or tabs

By default, each agent gets its own herdr workspace. herdr creates the worktree itself (`herdr worktree create`), so the sidebar shows each agent as a branch nested under its repo. The first time, herdr also opens a workspace for the repo's main checkout.

To open agents as tabs in your current workspace instead, set `layout = "tab"` in the same file.

| Layout | Use it when |
|---|---|
| `workspace` (default) | You want to see at a glance which agents are running and on which branch. Best when your main agent runs inside the repo, or you run a few agents at a time. |
| `tab` | You run many agents, or start them from a folder that isn't a git repo, and want a short sidebar. Agents appear as tabs next to yours; the sidebar doesn't show their branches. |

### Requirements

- herdr 0.9.5 or later (tested on 0.9.5, protocol 22)
- Python 3.8+ (3.11+ to read the config file)
- git 2.31 or later
- `jq`, used only by the skill's suggested wait loop
- macOS or Linux. Tested on macOS. Windows is not supported.

## YOLO mode (recommended)

Agents started with their normal approval prompts will often stop and wait for you to approve a command. That happens in a workspace you aren't looking at, so work stalls until you notice the notification and switch over.

**Turning on YOLO mode makes the whole flow much smoother.** Agents then run start to finish without stopping, and their workspaces close as soon as they're done. To turn it on for every run:

```toml
# ~/.config/herdr-worktree-agents/config.toml
yolo = true
```

You can also ask for it on a single run, and the skill passes `--yolo`. `--no-yolo` overrides the config for one run.

With YOLO on:

- Codex starts with `--dangerously-bypass-approvals-and-sandbox`, so it has no approval prompts and no sandbox.
- Claude starts with `--dangerously-skip-permissions`.

The trade-off is real. Nothing stops an agent from pushing, commenting on GitHub, or deleting files, except what its task tells it. Each agent works in its own worktree, which limits accidents to its own copy of the repo. It does not limit network access or commands that reach outside the repo. Use YOLO only on repos and tasks you trust.

The first time Claude starts in this mode, it shows a one-time warning. The skill stops and asks you to accept it, so it only interrupts once.

## How it knows an agent is finished

An agent's status alone isn't enough. herdr can show an agent as idle while a background task or subagent it started is still running. The watcher waits until all three of these are true:

1. **The agent marked itself done.** Its prompt includes a short contract: write the final report, then create a "done" file, but only after every subagent and background task has finished.
2. **herdr shows the agent as idle or done.**
3. **No command shells are running under the agent.** These are processes such as `zsh -c ...` or `bash -lc ...`, which is how Claude Code and Codex run commands, including background ones. Shells that existed before the task started don't count.

Once all three hold, the agent's label shows a countdown (`claude-pr42 · closing 1:45`) and herdr shows a notification. If anything changes, for example the agent starts working again, the countdown resets.

## What happens when an agent finishes

When the countdown ends, the watcher:

- copies the report to `~/.local/state/herdr-agents/runs/<run>/<name>.md`,
- closes the agent's workspace (or tab, in tab layout), which ends its terminal session,
- keeps the worktree and branch on disk, including any uncommitted changes,
- notifies you.

If the agent exits without marking itself done, or 12 hours pass without the work finishing, the workspace stays open and you get a notification.

## Removing worktrees: always your call

Once the agents are done, your main agent lists what's left and asks whether to remove it. For each worktree, it shows the path, the branch, and any new commits.

**If removing a worktree would delete anything, you get a warning first.** The agent shows a highlighted callout listing those files, labeled as code, plans, docs, artifacts, or config. That covers uncommitted files, and also files git ignores, such as a generated `report.html` in a git-ignored `out/` folder. Git deletes ignored files during `worktree remove` without asking, so the skill treats them as at risk. Caches and dependency folders like `node_modules` and `.venv` don't count.

> ⚠️ **`codex-pr42` has 3 files that removal would delete**
> - `docs/migration-plan.md`: plan, uncommitted
> - `src/retry.py`: code, uncommitted
> - `out/report.html`: artifact, ignored by git

Nothing is removed until you say yes. Even then, the cleanup script:

- skips any worktree whose agent workspace or tab is still open,
- skips worktrees with files at risk, unless you explicitly agreed to lose them,
- deletes a branch only if it has no new commits. Branches with commits are always kept.

You can also run it yourself at any time:

```bash
python3 <skill-dir>/scripts/cleanup.py --run <run>            # list, with warnings in color
python3 <skill-dir>/scripts/cleanup.py --run <run> --remove   # remove the ones with nothing at risk
```

## What it changes on your machine

- **Worktrees** under `~/.herdr/worktrees/<repo>/`, created by herdr (or with `git worktree add` in tab layout). To put them somewhere else, set `worktree_root = "/path"` in `~/.config/herdr-worktree-agents/config.toml`, or the `HWA_WORKTREE_ROOT` environment variable. Worktrees then go in `<root>/<repo>/<branch>`.
- **Branches** named `herdr/<run>-<name>` in your repo. When you approve cleanup, branches without new commits are deleted.
- **One line, `/.herdr-agent/`, in each repo's `.git/info/exclude`**, so the agent's report and done files never show up in `git status` or get committed. This file is local to your clone and is never pushed.
- **State and logs** in `~/.local/state/herdr-agents/runs/` (or `$XDG_STATE_HOME`).
- **A herdr workspace per agent**, plus one for the repo's main checkout if none is open. Agent workspaces close when the agent is done; the main-checkout workspace is yours to keep or close. In tab layout, agent tabs open in your current workspace instead, and closing that workspace closes any still open; their worktrees stay on disk.
- **Folder trust.** The first time Claude or Codex opens a worktree of a repo it hasn't trusted, it asks whether to trust the folder. The skill stops and asks you. Both tools save trust at the main repo root, so this happens once per repo.

## Limits

- **Subagent tracking relies on the agent keeping its promise.** Background shell commands are detected directly. In-process subagents are not visible from outside, so the watcher depends on the agent creating the done file only when they're finished. If an agent never creates the file, its workspace stays open.
- **The background-task check depends on how agents run commands today.** If Claude Code or Codex stop running commands as shell child processes, that check would miss them. The done file still keeps the workspace from closing early in that case.
- **`--pr` is GitHub-only.** It fetches `pull/<n>/head` from a remote (default `origin`; change it with `--remote`). On other hosts, pass `--base <ref>` instead.

## Checking on a run

```bash
jq .state ~/.local/state/herdr-agents/runs/<run>/<name>.json   # running, tab_closed, worktree_removed, ...
cat ~/.local/state/herdr-agents/runs/<run>/<name>.log
```

To keep an agent's workspace open, kill its watcher (`watcher_pid` in the same JSON file).

## License

MIT. See [LICENSE](LICENSE).
