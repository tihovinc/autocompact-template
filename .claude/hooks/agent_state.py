#!/usr/bin/env python3
"""Compaction-safe agent state for Claude Code: one hook script, four events.

.claude/settings.json registers it for the hook events below. The hooks call
it through agent_state.sh, a launcher that picks a working Python, because
the interpreter is `python3` on Linux and macOS but `python` on Windows.

  SessionStart   Reports where the session's progress file and plan are.
                 Runs at startup, on resume, and again after every compaction.
  SubagentStart  Reports to a side-task agent where its own progress file is.
  PreCompact     Prints instructions for the compaction summary, including
                 what the unchecked plan steps need from earlier work.
  PostCompact    Appends the finished summary to a log file.

The script reports facts (paths, plan status). The rules for how agents use
the files live in CLAUDE.md. It never blocks anything: every path exits 0,
and its own errors go to <state dir>/hook-errors.log.

Configuration (environment variables, all optional):

  AGENT_STATE_DIR          State folder, relative to the project root or
                           absolute. Default: .agent-state
  AGENT_RUN_ID             Name of the run folder. Default: the session id.
                           Set it to share state between chained runs.
  AGENT_PLAN_FILE          Plan file, relative to the project root or
                           absolute. Default: PLAN.md
  AGENT_STATE_SKIP_AGENTS  Comma-separated agent types that get no progress
                           file. Default: Explore,Plan,statusline-setup,
                           claude-code-guide,web-fetch
  AGENT_STATE_LOG_SUMMARY  Set to 0 to keep summary text out of the log.

Run `python3 .claude/hooks/agent_state.py --check` (`python` on Windows) to
see what the script would report for the current project. Standard library
only, Python 3.8+.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

HOOK_LABEL = "the project's agent_state hook"
RULES_POINTER = 'CLAUDE.md, section "Agent state"'

DEFAULT_STATE_DIR = ".agent-state"
DEFAULT_PLAN_FILE = "PLAN.md"
DEFAULT_SKIP_AGENTS = "Explore,Plan,statusline-setup,claude-code-guide,web-fetch"

LOG_FILE = "compaction-log.jsonl"
ERROR_LOG_FILE = "hook-errors.log"

# Claude Code cuts PreCompact stdout at 10,000 characters and replaces other
# hook output above 10,000 characters with a short preview. Stay well below.
MAX_PRECOMPACT_CHARS = 9000
MAX_CONTEXT_CHARS = 6000
MAX_TASK_FILES_LISTED = 12
MAX_READ_BYTES = 512 * 1024

STEP_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[([ xX])\]\s+(.*?)\s*$")
NEEDS_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?[*_]{0,2}needs[*_]{0,2}\s*:\s*[*_]{0,2}\s*(.*?)\s*$",
    re.IGNORECASE,
)
PLAN_HEADER_RE = re.compile(
    r"^\s*(?:[-*+#]+\s+)?[*_]{0,2}plan[*_]{0,2}\s*:\s*[*_]{0,2}\s*`?([^`]+?)`?\s*$",
    re.IGNORECASE,
)
FENCE_RE = re.compile(r"^\s*(```|~~~)")
EMPTY_NEEDS = {"", "-", "--", "–", "—", "none", "nothing", "n/a", "na"}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def clip(text: str, limit: int) -> str:
    """Shorten text to at most `limit` characters."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def safe_component(value: Any, fallback: str) -> str:
    """Turn an arbitrary value into a single safe path component."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip(".-")
    return cleaned[:80] or fallback


def read_text(path: Path) -> Optional[str]:
    """Read a text file leniently. Returns None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_READ_BYTES)
    except OSError:
        return None
    return data.decode("utf-8-sig", errors="replace")


def describe_file(path: Path) -> str:
    """One factual phrase about a file: missing, or size and age."""
    try:
        info = path.stat()
    except (OSError, ValueError):
        return "does not exist yet"
    if not is_file(path):
        return "exists but is not a regular file"
    text = read_text(path) or ""
    lines = len(text.splitlines())
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(info.st_mtime))
    return "exists, %d lines, last updated %s" % (lines, stamp)


def first_line(path: Path) -> str:
    """First non-empty line of a file, without Markdown heading marks."""
    text = read_text(path) or ""
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return clip(stripped, 80)
    return ""


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --------------------------------------------------------------------------
# Plan parsing
# --------------------------------------------------------------------------

@dataclass
class Step:
    title: str
    done: bool
    needs: List[str] = field(default_factory=list)


def parse_plan(text: str) -> List[Step]:
    """Read checkbox steps and their `Needs:` lines from a Markdown plan.

    A step is any task-list item:   - [ ] title    or    - [x] title
    A `Needs:` line belongs to the closest step above it. Fenced code blocks
    are ignored.
    """
    steps: List[Step] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        step = STEP_RE.match(line)
        if step:
            steps.append(Step(title=step.group(2), done=step.group(1) != " "))
            continue
        needs = NEEDS_RE.match(line)
        if needs and steps:
            value = needs.group(1).strip()
            if value.lower() not in EMPTY_NEEDS:
                steps[-1].needs.append(value)
    return steps


def plan_path_from_progress(main_file: Path) -> Optional[str]:
    """A `Plan: <path>` line near the top of the main progress file."""
    text = read_text(main_file)
    if not text:
        return None
    for line in text.splitlines()[:15]:
        match = PLAN_HEADER_RE.match(line)
        if match:
            return match.group(1).strip()
    return None


# --------------------------------------------------------------------------
# Context: where everything lives for this hook call
# --------------------------------------------------------------------------

@dataclass
class Context:
    project: Path
    state_root: Path
    run: str
    run_from_env: bool
    run_dir: Path
    main_file: Path
    tasks_dir: Path
    plan_file: Optional[Path]
    plan_looked_for: List[Path]
    steps: List[Step]
    dry_run: bool = False

    def task_file(self, agent_id: Any) -> Path:
        return self.tasks_dir / (safe_component(agent_id, "unknown-agent") + ".md")


def project_dir(payload: Dict[str, Any]) -> Path:
    """Project root: Claude Code exports it; otherwise infer it.

    `cwd` in the hook input follows the agent when it changes directory or
    enters a worktree, so it is only the last resort.
    """
    raw = os.environ.get("CLAUDE_PROJECT_DIR")
    if not raw:
        here = Path(os.path.abspath(__file__))
        if here.parent.name == "hooks" and here.parent.parent.name == ".claude":
            raw = str(here.parent.parent.parent)
    raw = raw or payload.get("cwd") or os.getcwd()
    return Path(os.path.abspath(str(raw)))


def resolve_in_project(project: Path, raw: str) -> Path:
    try:
        path = Path(raw).expanduser()
    except (RuntimeError, ValueError):
        path = Path(raw)
    return path if path.is_absolute() else project / path


def state_root_for(project: Path) -> Path:
    raw = os.environ.get("AGENT_STATE_DIR", "").strip() or DEFAULT_STATE_DIR
    return resolve_in_project(project, raw)


def is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def build_context(payload: Dict[str, Any], dry_run: bool = False) -> Context:
    project = project_dir(payload)
    state_root = state_root_for(project)

    env_run = os.environ.get("AGENT_RUN_ID", "").strip()
    run = safe_component(env_run or payload.get("session_id"), "no-session")
    run_dir = state_root / run
    main_file = run_dir / "main.md"

    # Plan lookup: a `Plan:` line in the main progress file wins, then the
    # AGENT_PLAN_FILE variable, then PLAN.md in the project root.
    candidates: List[Path] = []
    header = plan_path_from_progress(main_file)
    if header:
        candidates.append(resolve_in_project(project, header))
    env_plan = os.environ.get("AGENT_PLAN_FILE", "").strip()
    candidates.append(resolve_in_project(project, env_plan or DEFAULT_PLAN_FILE))

    plan_file: Optional[Path] = None
    steps: List[Step] = []
    for candidate in candidates:
        if is_file(candidate):
            plan_file = candidate
            steps = parse_plan(read_text(candidate) or "")
            break

    return Context(
        project=project,
        state_root=state_root,
        run=run,
        run_from_env=bool(env_run),
        run_dir=run_dir,
        main_file=main_file,
        tasks_dir=run_dir / "tasks",
        plan_file=plan_file,
        plan_looked_for=candidates,
        steps=steps,
        dry_run=dry_run,
    )


def skipped_agent_types() -> List[str]:
    raw = os.environ.get("AGENT_STATE_SKIP_AGENTS")
    if raw is None:
        raw = DEFAULT_SKIP_AGENTS
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


# --------------------------------------------------------------------------
# Sentences shared by several events
# --------------------------------------------------------------------------

def plan_status(ctx: Context) -> str:
    if ctx.plan_file is None:
        looked = ", ".join(str(path) for path in ctx.plan_looked_for)
        return "Plan file: none found (looked for %s)." % looked
    if not ctx.steps:
        return "Plan file: %s (it has no checkbox steps)." % ctx.plan_file
    total = len(ctx.steps)
    open_steps = [step for step in ctx.steps if not step.done]
    if not open_steps:
        return "Plan file: %s. All %d steps are checked off." % (ctx.plan_file, total)
    return 'Plan file: %s. %d of %d steps are checked off; the next unchecked step is "%s".' % (
        ctx.plan_file,
        total - len(open_steps),
        total,
        clip(open_steps[0].title, 160),
    )


def task_files_status(ctx: Context) -> str:
    try:
        files = sorted(path for path in ctx.tasks_dir.glob("*.md") if is_file(path))
    except (OSError, ValueError):
        files = []
    if not files:
        return "Side-task progress files: none yet (they go in %s, one per agent id)." % ctx.tasks_dir
    shown = []
    for path in files[:MAX_TASK_FILES_LISTED]:
        title = first_line(path)
        shown.append('%s ("%s")' % (path.name, title) if title else path.name)
    extra = len(files) - len(shown)
    tail = " and %d more" % extra if extra > 0 else ""
    return "Side-task progress files in %s: %s%s." % (ctx.tasks_dir, ", ".join(shown), tail)


# --------------------------------------------------------------------------
# Event handlers. Each returns the text to print, or None for no output.
# --------------------------------------------------------------------------

def on_session_start(payload: Dict[str, Any], ctx: Context) -> Optional[str]:
    """Plain stdout from a SessionStart hook is added to the model's context."""
    source = str(payload.get("source") or "startup")
    if source == "compact":
        return after_compact_text(payload, ctx)

    agent_id = payload.get("agent_id")
    if agent_id:
        # `agent_id` is only present when a hook fires inside a subagent.
        # Report that agent's own file, never the main session's.
        task_file = ctx.task_file(agent_id)
        lines = ["Agent state (reported by %s):" % HOOK_LABEL]
        lines.append(
            "- This conversation is the side task with agent id %s. Its progress file: %s (%s)."
            % (agent_id, task_file, describe_file(task_file))
        )
        lines.append("- %s belongs to the main session only." % ctx.main_file)
        lines.append("- How these files are used: %s." % RULES_POINTER)
        return clip_block("\n".join(lines), MAX_CONTEXT_CHARS)

    lines = ["Agent state (reported by %s):" % HOOK_LABEL]
    lines.append(
        "- Progress file of this session: %s (%s)." % (ctx.main_file, describe_file(ctx.main_file))
    )
    lines.append("- " + plan_status(ctx))
    lines.append("- " + task_files_status(ctx))
    if ctx.run_from_env:
        lines.append(
            "- The run folder name %s comes from AGENT_RUN_ID, so earlier runs of the "
            "same work share these files." % ctx.run
        )
    if source == "fork":
        if ctx.run_from_env:
            lines.append(
                "- This session is a fork of an earlier session and shares the progress "
                "file above with it."
            )
        else:
            lines.append(
                "- This session is a fork of an earlier session. The progress file above is "
                "new and separate from the earlier session's file."
            )
    lines.append("- How these files are used: %s." % RULES_POINTER)
    return clip_block("\n".join(lines), MAX_CONTEXT_CHARS)


def after_compact_text(payload: Dict[str, Any], ctx: Context) -> str:
    lines = ["Agent state after compaction (reported by %s):" % HOOK_LABEL]
    lines.append(
        "- This conversation was just compacted. Detail that is in neither the summary "
        "nor a progress file is no longer in context."
    )
    agent_id = payload.get("agent_id")
    if agent_id:
        task_file = ctx.task_file(agent_id)
        lines.append(
            "- This conversation is the side task with agent id %s. Its progress file: %s (%s)."
            % (agent_id, task_file, describe_file(task_file))
        )
        lines.append("- %s belongs to the main session only." % ctx.main_file)
    else:
        lines.append(
            "- The hook input does not say whether this conversation is the main session "
            "or a side task."
        )
        lines.append(
            "- Main session progress file: %s (%s)." % (ctx.main_file, describe_file(ctx.main_file))
        )
        lines.append("- " + task_files_status(ctx))
        lines.append("- " + plan_status(ctx) + " The plan belongs to the main session.")
    lines.append("- What to do after a compaction: %s." % RULES_POINTER)
    text = clip_block("\n".join(lines), MAX_CONTEXT_CHARS)
    log_event(ctx, payload, {"source": "compact", "context_chars": len(text)})
    return text


def on_subagent_start(payload: Dict[str, Any], ctx: Context) -> Optional[str]:
    """SubagentStart only accepts JSON with additionalContext."""
    agent_id = str(payload.get("agent_id") or "").strip()
    agent_type = str(payload.get("agent_type") or "").strip()
    # Internal helper agents report an empty type; read-only agents cannot
    # write a progress file. Neither gets one.
    if not agent_id or not agent_type or agent_type.lower() in skipped_agent_types():
        return None

    # Keep this text identical on every run for the same agent: Claude Code
    # skips re-injecting SubagentStart context the agent already holds, and
    # this hook runs again on resume and for every agent-team message.
    task_file = ctx.task_file(agent_id)
    text = (
        "Agent state (reported by %s): this agent is a side task (agent id %s, type %s). "
        "Its progress file is %s. If that file already exists, it holds this agent's earlier "
        "progress. "
        "%s belongs to the main session only. "
        "Project convention (%s): a side task that runs for more than a few steps keeps its "
        "progress file current (task, what is done, decisions, interfaces, open issues, next "
        "action), reads the file first if it already exists, and names the file in its final "
        "report."
        % (
            HOOK_LABEL,
            agent_id,
            agent_type,
            task_file,
            ctx.main_file,
            RULES_POINTER,
        )
    )
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SubagentStart",
                "additionalContext": clip_block(text, MAX_CONTEXT_CHARS),
            }
        }
    )


PRECOMPACT_HEAD = """\
Instructions for this compaction summary (from {label}).

The summary is the only memory the continuing agent will have of this conversation. Write it for that agent.

Keep exactly as written in the conversation:
- file paths, identifiers, function and type signatures, commands, config keys, version numbers
- error messages that are still being worked on
- the path of this agent's own progress file and the path of the plan file

Keep in substance:
- which plan step or side task is in progress, what is finished and what remains
- every decision with its reason, and every approach that failed with the reason it failed
- interfaces, names and terminology that later code or documentation has to match
- verification status: which tests, builds and documentation checks pass, fail or have not run
- work in progress that is not yet saved to disk
- side tasks that are still running, what each one is doing and where its progress file is
- instructions and constraints given by the user

Drop: raw tool output, contents of files that exist on disk, debugging detail for problems that are solved.
"""


def on_pre_compact(payload: Dict[str, Any], ctx: Context) -> Optional[str]:
    """Stdout of a PreCompact hook becomes instructions for the summary."""
    parts = [PRECOMPACT_HEAD.format(label=HOOK_LABEL).strip()]
    agent_id = payload.get("agent_id")
    open_steps = [step for step in ctx.steps if not step.done]

    if agent_id:
        parts.append(
            "This conversation is a side task (agent id %s). Its progress file is %s. "
            "Preserve the task brief it was given, that path, and what remains of the task."
            % (agent_id, ctx.task_file(agent_id))
        )
    else:
        state = ["State files:"]
        state.append("- main session progress file: %s" % ctx.main_file)
        state.append("- side-task progress files: %s" % (ctx.tasks_dir / "<agent id>.md"))
        if ctx.plan_file is not None:
            state.append("- plan file: %s" % ctx.plan_file)
        parts.append("\n".join(state))

        if open_steps:
            head = (
                "If this conversation is the MAIN session: the plan steps below are still "
                "unchecked. Preserve everything in the conversation that they depend on."
            )
            tail = (
                "If this conversation is a SIDE TASK (a subagent or a fork): the plan steps "
                "above belong to the main session. Preserve the task brief you were given, the "
                "path of your own progress file, and what remains of your task."
            )
            used = sum(len(part) + 2 for part in parts) + len(head) + len(tail) + 4
            listing = open_step_lines(open_steps, MAX_PRECOMPACT_CHARS - used)
            parts.append(head + "\n" + "\n".join(listing))
            parts.append(tail)
        else:
            parts.append(
                "If this conversation is a SIDE TASK (a subagent or a fork): preserve the task "
                "brief you were given, the path of your own progress file, and what remains of "
                "your task."
            )

    text = clip_block("\n\n".join(parts), MAX_PRECOMPACT_CHARS)
    log_event(
        ctx,
        payload,
        {
            "trigger": payload.get("trigger"),
            "instructions_chars": len(text),
            "unchecked_steps": len(open_steps),
            "user_instructions_given": bool(payload.get("custom_instructions")),
        },
    )
    return text


def open_step_lines(open_steps: List[Step], budget: int) -> List[str]:
    """One line per unchecked step, earliest first, within a character budget."""
    lines: List[str] = []
    used = 0
    for index, step in enumerate(open_steps):
        line = "- " + clip(step.title, 200)
        if step.needs:
            line += " | needs: " + clip("; ".join(step.needs), 600)
        if used + len(line) + 1 > budget - 80:
            lines.append(
                "- ... and %d more unchecked step(s); see the plan file." % (len(open_steps) - index)
            )
            break
        lines.append(line)
        used += len(line) + 1
    return lines


def on_post_compact(payload: Dict[str, Any], ctx: Context) -> Optional[str]:
    """PostCompact cannot change anything; it is used for the audit log."""
    summary = payload.get("compact_summary")
    summary_text = summary if isinstance(summary, str) else ""
    record: Dict[str, Any] = {
        "trigger": payload.get("trigger"),
        "summary_chars": len(summary_text),
    }
    if os.environ.get("AGENT_STATE_LOG_SUMMARY", "1").strip() != "0":
        record["summary"] = summary_text
    log_event(ctx, payload, record)
    return None


HANDLERS = {
    "SessionStart": on_session_start,
    "SubagentStart": on_subagent_start,
    "PreCompact": on_pre_compact,
    "PostCompact": on_post_compact,
}


# --------------------------------------------------------------------------
# Output, logging, error handling
# --------------------------------------------------------------------------

def clip_block(text: str, limit: int) -> str:
    """Hard cap for a multi-line block; keeps line breaks."""
    if len(text) <= limit:
        return text
    return text[: limit - 20].rstrip() + "\n[shortened]"


def emit(text: str) -> None:
    """Write UTF-8 to stdout whatever the console encoding is."""
    data = text.encode("utf-8", errors="replace")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (AttributeError, OSError, ValueError):
        sys.stdout.write(text)
        sys.stdout.flush()


def log_event(ctx: Context, payload: Dict[str, Any], extra: Dict[str, Any]) -> None:
    """Append one JSON line per compaction-related event to the run's log.

    `payload_keys` and the agent fields show what your Claude Code version
    really sends, including whether a subagent's compaction is identified.
    """
    if ctx.dry_run:
        return
    record: Dict[str, Any] = {
        "time": utc_now(),
        "event": payload.get("hook_event_name"),
        "session_id": payload.get("session_id"),
        "agent_id": payload.get("agent_id"),
        "agent_type": payload.get("agent_type"),
        "payload_keys": sorted(str(key) for key in payload.keys()),
    }
    record.update(extra)
    try:
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        with open(ctx.run_dir / LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def report_error() -> None:
    """Record an unexpected error without disturbing the session."""
    try:
        root = state_root_for(project_dir({}))
        root.mkdir(parents=True, exist_ok=True)
        with open(root / ERROR_LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write("%s\n%s\n" % (utc_now(), traceback.format_exc()))
    except Exception:  # noqa: BLE001 - nothing useful left to do
        pass


def read_payload() -> Optional[Dict[str, Any]]:
    try:
        raw = sys.stdin.buffer.read()
    except (AttributeError, OSError, ValueError):
        return None
    try:
        payload = json.loads(raw.decode("utf-8-sig", errors="replace"))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


# --------------------------------------------------------------------------
# Check mode and entry point
# --------------------------------------------------------------------------

def run_check() -> None:
    """Show what each event would report for this project. Writes nothing."""
    base = {"session_id": "check-session", "cwd": os.getcwd()}
    samples = [
        ("SessionStart (source=startup)", {"hook_event_name": "SessionStart", "source": "startup"}),
        (
            "SubagentStart",
            {"hook_event_name": "SubagentStart", "agent_id": "agent-check", "agent_type": "general-purpose"},
        ),
        ("PreCompact (trigger=auto)", {"hook_event_name": "PreCompact", "trigger": "auto"}),
        ("SessionStart (source=compact)", {"hook_event_name": "SessionStart", "source": "compact"}),
    ]
    ctx = build_context(dict(base), dry_run=True)
    out = [
        "agent_state.py check",
        "  python:       %s" % sys.version.split()[0],
        "  project root: %s" % ctx.project,
        "  state folder: %s" % ctx.state_root,
        "  run folder:   %s" % ctx.run_dir,
        "  " + plan_status(ctx),
        "  unchecked steps with a Needs line: %d"
        % len([step for step in ctx.steps if not step.done and step.needs]),
    ]
    for title, extra in samples:
        payload = dict(base)
        payload.update(extra)
        handler = HANDLERS[str(payload["hook_event_name"])]
        text = handler(payload, build_context(payload, dry_run=True)) or "(no output)"
        out.append("")
        out.append("----- %s: %d characters -----" % (title, len(text)))
        out.append(text)
    emit("\n".join(out) + "\n")


def main(argv: Optional[List[str]] = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        emit((__doc__ or "") + "\n")
        return
    if args and args[0] == "--check":
        run_check()
        return
    if sys.stdin is None or sys.stdin.isatty():
        sys.stderr.write(
            "agent_state.py is a Claude Code hook and expects hook JSON on stdin.\n"
            "Run it with --check to see what it would report, or --help for details.\n"
        )
        return

    payload = read_payload()
    if payload is None:
        return
    handler = HANDLERS.get(str(payload.get("hook_event_name")))
    if handler is None:
        return
    text = handler(payload, build_context(payload))
    if text:
        emit(text)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - a hook must never break the session
        report_error()
    # Always 0. Exit code 2 from a PreCompact hook would block compaction.
    sys.exit(0)
