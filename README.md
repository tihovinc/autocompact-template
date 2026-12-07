# Compaction-safe agent state for Claude Code

A small template that keeps long Claude Code runs on track when the context window is compacted. It works for unattended `claude -p` runs, for interactive sessions, and for the side agents those sessions start in parallel.

It is one Python script with a small launcher, one settings file and two sections of `CLAUDE.md`. No dependencies beyond Python 3.8.

## The problem

When a conversation gets long, Claude Code replaces it with a summary. The summary is written by the model, and it can drop exactly the detail a later step of your plan needs: an interface agreed in step 2, the reason an approach was rejected, the name used in the documentation. In an unattended run nobody is there to notice.

## How it works

Two ideas:

1. **State lives in files, not in the summary.** Every agent keeps a short progress file and updates it after each step. Compaction cannot touch a file on disk.
2. **The plan says what later steps need.** Each plan step can carry a `Needs:` line. Before a compaction, the `Needs:` lines of all unfinished steps go to the summarizer as instructions.

Claude Code hooks do the mechanical part:

| Moment | Hook event | What the script does |
| :-- | :-- | :-- |
| A session starts or resumes | `SessionStart` | Reports where the progress file and the plan are, and how far the plan is |
| A side agent starts | `SubagentStart` | Reports where that agent's own progress file is |
| Just before a compaction | `PreCompact` | Gives the summarizer instructions: what to keep, plus the `Needs:` lines of every unchecked plan step |
| Right after a compaction | `SessionStart` (source `compact`) | Reports again where the state files are |
| After a compaction | `PostCompact` | Appends the summary to a log, so you can see what survived |

The rules for agents (when to update the file, what goes in it) are in `CLAUDE.md`, together with a `Compact Instructions` section. The script only reports facts such as paths and plan status. The Claude Code documentation recommends this split: static instructions in `CLAUDE.md`, factual statements from hooks.

```
.agent-state/
  <run>/
    main.md                 progress file of the main session
    tasks/<agent-id>.md     one progress file per side agent
    compaction-log.jsonl    written by the hook
```

`<run>` is the session id, or the value of `AGENT_RUN_ID` if you set it.

## Install

For a new project, use this repository as a template. For an existing project:

1. Copy the two files in `.claude/hooks/` into your repository: `agent_state.py` and its launcher `agent_state.sh`.
2. Merge `.claude/settings.json` into your own: the four `hooks` entries and the `permissions.allow` rule.
3. Append the two sections of `CLAUDE.md` (`Agent state` and `Compact Instructions`) to your own `CLAUDE.md`.
4. Add `.agent-state/` to your `.gitignore`, and the `*.sh text eol=lf` line from `.gitattributes` to yours.
5. Optional: write your plan as `PLAN.md`. See `PLAN.example.md`.

**Which Python.** The hooks call the launcher, which tries `python3`, `python` and `py` and uses the first one that really runs Python 3.8 or later. This matters on Windows, where `python3` is often missing or is a Microsoft Store stub that only fails.

**Windows.** The launcher is a shell script, so the hooks need [Git for Windows](https://git-scm.com/downloads/win): Claude Code runs shell hooks in its Git Bash. After installing Git or Python, restart Claude Code or the desktop app so it sees the new `PATH`. Without Git Bash, call Python directly instead, in each of the four handlers:

```json
{ "type": "command", "command": "python", "args": ["${CLAUDE_PROJECT_DIR}/.claude/hooks/agent_state.py"], "timeout": 30 }
```

## Use

### Unattended runs

```bash
export AGENT_PLAN_FILE=docs/plans/feature-x.md   # default: PLAN.md
export AGENT_RUN_ID=feature-x                    # optional, see below
claude -p "Work through the plan. Finish the next unchecked step, verify it, then stop." \
  --permission-mode acceptEdits
```

- **Do not use `--bare`.** Bare mode skips hooks and `CLAUDE.md`, so nothing in this template runs.
- **Chained runs.** With the same `AGENT_RUN_ID`, every new run finds the progress file of the previous one and reads it first. This lets you run one fresh session per plan step. Do not run two sessions with the same `AGENT_RUN_ID` at the same time: they would share `main.md`.
- **Permissions.** In a folder that was never trusted in an interactive session, `claude -p` runs the project's hooks but ignores its `permissions.allow` rules. Give the run its permissions on the command line, as you already do for the files it edits.
- **CI.** `.agent-state/` is ignored by git. To carry state from one CI job to the next, keep the folder as a cache or an artifact.

### Interactive sessions

Start `claude` as usual. The hook reports the progress file at startup and after each compaction, including after a manual `/compact`.

If the plan is not `PLAN.md`, either set `AGENT_PLAN_FILE` before starting, or let the agent put a line `Plan: <path>` near the top of `main.md`. That line wins over the variable. A plan written in Claude Code's plan mode is restored by Claude Code itself after a compaction and does not need this.

### Side agents

Each side agent gets its own file under `tasks/`, so parallel agents never write the same file. The main session sees the list of task files, with the first line of each, at startup and after a compaction.

The built-in read-only agent types (`Explore`, `Plan` and a few helpers) get no progress file. Change the list with `AGENT_STATE_SKIP_AGENTS`.

## Writing a plan the hook can use

- Each step is a checkbox: `- [ ]` open, `- [x]` finished. The agent ticks steps as it completes them.
- A `Needs:` line under a step says what the step depends on from earlier work. Several lines per step are fine. `Needs: none` is ignored.
- Everything else in the file is free text. Fenced code blocks are skipped.

A good `Needs:` line names the thing and what matters about it: "field names and types of `ExportRow`", not "step 1". If a plan has no `Needs:` lines, the summarizer still gets the titles of the unchecked steps.

## Configuration

All settings are optional environment variables, read by the hook script.

| Variable | Default | Meaning |
| :-- | :-- | :-- |
| `AGENT_STATE_DIR` | `.agent-state` | State folder, relative to the project root or absolute. If you change it, change the `permissions.allow` rule and `.gitignore` too. Keep it outside `.claude/`, which Claude Code protects against agent writes |
| `AGENT_RUN_ID` | session id | Name of the run folder. Set it to share state between chained runs |
| `AGENT_PLAN_FILE` | `PLAN.md` | Plan file, relative to the project root or absolute |
| `AGENT_STATE_SKIP_AGENTS` | `Explore,Plan,statusline-setup,claude-code-guide,web-fetch` | Agent types that get no progress file |
| `AGENT_STATE_LOG_SUMMARY` | `1` | Set to `0` to keep summary text out of the log |

## Check that it works

On Windows, type `python` where the commands below say `python3`.

1. See what the script would report for your project. This writes nothing:

   ```bash
   python3 .claude/hooks/agent_state.py --check
   ```

2. Run the tests. They replay the hook input formats from the Claude Code hooks reference:

   ```bash
   python3 -m unittest discover -s tests -v
   ```

3. Check it live on your Claude Code version. Start a session in the project: `claude` in a terminal, or a Local session in the desktop app.
   - Ask: "Which progress file did the agent_state hook report?" The answer should be a path under `.agent-state/`.
   - Run `/compact`, then open `.agent-state/<session-id>/compaction-log.jsonl`. Expect a `PreCompact`, a `PostCompact` and a `SessionStart` record.
   - Ask: "Start a general-purpose subagent and have it tell you which progress file it was given." The answer should be a path under `tasks/`.
   - In the terminal, `/hooks` lists the configured hooks. The four events should be there.

If a hook does not fire:

- Errors inside the script go to `.agent-state/hook-errors.log`.
- In the terminal, start Claude Code with `--debug` and look for the hook lines in the debug log.
- On Windows, check that Git for Windows is installed and that `python --version` works in a new terminal, then restart Claude Code or the desktop app.

## Limits and known issues

- **Summaries stay model-written.** The instructions make it more likely that the right things survive. The progress file is what you can rely on.
- **`CLAUDE.md` is guidance, not enforcement.** Agents usually follow it. Nothing forces an agent to update its progress file.
- **Whose compaction is it?** The hooks reference says hook input carries `agent_id` and `agent_type` inside a subagent. A user bug report for Claude Code v2.1.259 says the compaction hooks fired for a background subagent's compaction without those fields. The script therefore prints text that is correct for either reader when the fields are missing. The `agent_id` and `payload_keys` values in the log show what your version sends.
- **Side agents after their own compaction.** The text from `SubagentStart` is injected again only when that hook next runs for the same agent. In between, the summary instructions ask the summarizer to keep the agent's progress file path.
- **Forks.** A fork inherits the main session's history, including the path of `main.md`. `CLAUDE.md` tells side tasks to write only their own file.
- **Custom agents with `omitClaudeMd: true`** do not see the rules in `CLAUDE.md`. They still get the short convention text from `SubagentStart`.
- **Platforms.** The tests pass on Linux with Python 3.8, 3.11, 3.12 and 3.13, with `dash` and `bash` for the launcher, and on Windows, where the launcher tests are skipped. Checked live on Windows in a Local session of the Claude desktop app: all four hook events fired and their output reached the session. macOS is untested.
- **Not yet exercised live.** A compaction that Claude Code triggers on its own, a side agent's own compaction, and unattended `claude -p` runs. They use the same code as the cases above, but no live run has confirmed them yet.
- **Moving target.** Written against the Claude Code documentation of December 2026 (CLI 2.1.x). Hook behaviour changes between versions, so repeat the live check after upgrades.

## Security and privacy

- Hooks are shell commands that run with your user's permissions. Read `agent_state.py` and `agent_state.sh` before you use them: the script uses the standard library only, makes no network calls, and writes only inside the state folder. The launcher only finds Python and starts the script.
- `claude -p` runs a project's hooks without a trust prompt. This is standard Claude Code behaviour and worth knowing whenever a repository ships a `.claude/settings.json`.
- The `permissions.allow` rule lets agents edit files inside `.agent-state/` without asking, and nothing else.
- `compaction-log.jsonl` stores conversation summaries, which can contain code and anything else that appeared in the conversation. The folder is ignored by git for that reason. Set `AGENT_STATE_LOG_SUMMARY=0` to log sizes only.

## Requirements

- Claude Code with the `SessionStart`, `SubagentStart`, `PreCompact` and `PostCompact` hook events
- Python 3.8 or later, on `PATH` as `python3`, `python` or `py`
- A POSIX `sh` for the launcher: present on Linux and macOS, part of Git for Windows on Windows

## References

- [Hooks reference](https://code.claude.com/docs/en/hooks): input and output of each event
- [Re-inject context after compaction](https://code.claude.com/docs/en/hooks-guide#re-inject-context-after-compaction)
- [What survives compaction](https://code.claude.com/docs/en/context-window#what-survives-compaction)
- [When context fills up](https://code.claude.com/docs/en/how-claude-code-works#when-context-fills-up): the `Compact Instructions` section
- [Subagents](https://code.claude.com/docs/en/sub-agents): what a subagent loads, auto-compaction
- [Protected paths](https://code.claude.com/docs/en/permission-modes#protected-paths)
- [What runs before you trust a folder](https://code.claude.com/docs/en/permissions#what-runs-before-you-trust-a-folder)
- [Run Claude Code programmatically](https://code.claude.com/docs/en/headless): `claude -p` and bare mode

## License

BSD 3-Clause. See [LICENSE](LICENSE).

This project is not affiliated with Anthropic.
