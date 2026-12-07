"""Tests for .claude/hooks/agent_state.py.

They feed the script the JSON that Claude Code sends to hooks (as described
in the hooks reference) and check what comes back. Run from the repo root:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / ".claude" / "hooks" / "agent_state.py"
LAUNCHER = REPO / ".claude" / "hooks" / "agent_state.sh"
SETTINGS = REPO / ".claude" / "settings.json"

spec = importlib.util.spec_from_file_location("agent_state", SCRIPT)
agent_state = importlib.util.module_from_spec(spec)
sys.modules["agent_state"] = agent_state
spec.loader.exec_module(agent_state)

PLAN = """\
# Plan: demo

- [x] 1. Define the data model
  - Produces: `Row` in src/model.py
- [ ] 2. Implement the writer
  - Needs: field names of `Row`; the delimiter decision
- [ ] 3. Write the guide
  - **Needs:** final CLI flags from step 2
"""


class HookCase(unittest.TestCase):
    """Base class: a temporary project and a helper that runs the hook."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

    def run_hook(self, payload, env=None, raw=None, args=()):
        environ = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
        environ["CLAUDE_PROJECT_DIR"] = str(self.project)
        environ.update(env or {})
        if raw is None:
            raw = json.dumps(payload).encode("utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environ,
            cwd=str(self.project),
            timeout=60,
        )
        return result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")

    def payload(self, event, **extra):
        data = {
            "session_id": "sess-1",
            "transcript_path": str(self.project / "transcript.jsonl"),
            "cwd": str(self.project),
            "hook_event_name": event,
        }
        data.update(extra)
        return data

    def write_plan(self, text=PLAN, name="PLAN.md"):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_dir(self, run="sess-1"):
        return self.project / ".agent-state" / run

    def log_records(self, run="sess-1"):
        log = self.run_dir(run) / "compaction-log.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


class PlanParsing(unittest.TestCase):
    def test_steps_and_needs(self):
        steps = agent_state.parse_plan(PLAN)
        self.assertEqual([s.done for s in steps], [True, False, False])
        self.assertEqual(steps[1].title, "2. Implement the writer")
        self.assertEqual(steps[1].needs, ["field names of `Row`; the delimiter decision"])
        self.assertEqual(steps[2].needs, ["final CLI flags from step 2"])
        self.assertEqual(steps[0].needs, [])

    def test_bullet_and_numbered_variants(self):
        text = "* [ ] star\n+ [X] plus\n1. [ ] numbered\n2) [x] paren\n- [] not a step\n- plain bullet\n"
        steps = agent_state.parse_plan(text)
        self.assertEqual([s.title for s in steps], ["star", "plus", "numbered", "paren"])
        self.assertEqual([s.done for s in steps], [False, True, False, True])

    def test_needs_variants_and_empty_values(self):
        text = (
            "- [ ] a\n"
            "  Needs: one\n"
            "  - needs: two\n"
            "  - **Needs**: three\n"
            "  - Needs: none\n"
            "  - Needs: -\n"
            "  It needs: not a needs line\n"
        )
        steps = agent_state.parse_plan(text)
        self.assertEqual(steps[0].needs, ["one", "two", "three"])

    def test_needs_before_any_step_is_ignored(self):
        self.assertEqual(agent_state.parse_plan("Needs: orphan\n"), [])

    def test_fenced_code_is_ignored(self):
        text = "- [ ] real\n```\n- [ ] inside fence\nNeeds: fenced\n```\n- [ ] also real\n"
        steps = agent_state.parse_plan(text)
        self.assertEqual([s.title for s in steps], ["real", "also real"])
        self.assertEqual(steps[0].needs, [])

    def test_safe_component(self):
        self.assertEqual(agent_state.safe_component("../../etc/passwd", "x"), "etc-passwd")
        self.assertEqual(agent_state.safe_component("", "fallback"), "fallback")
        self.assertEqual(agent_state.safe_component("...", "fallback"), "fallback")
        self.assertEqual(agent_state.safe_component("agent-abc_1.2", "x"), "agent-abc_1.2")
        self.assertLessEqual(len(agent_state.safe_component("a" * 500, "x")), 80)


class SessionStart(HookCase):
    def test_startup_reports_paths_and_plan(self):
        self.write_plan()
        code, out, _ = self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertEqual(code, 0)
        self.assertIn(str(self.run_dir() / "main.md"), out)
        self.assertIn("does not exist yet", out)
        self.assertIn("1 of 3 steps are checked off", out)
        self.assertIn('next unchecked step is "2. Implement the writer"', out)
        self.assertIn('CLAUDE.md, section "Agent state"', out)
        # Plain text, so Claude Code adds it to context as is.
        self.assertFalse(out.lstrip().startswith("{"))

    def test_startup_creates_nothing_on_disk(self):
        self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertFalse((self.project / ".agent-state").exists())

    def test_existing_progress_file_is_described(self):
        main = self.run_dir() / "main.md"
        main.parent.mkdir(parents=True)
        main.write_text("Task: demo\nDone: step 1\n", encoding="utf-8")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="resume"))
        self.assertIn("exists, 2 lines, last updated", out)

    def test_missing_plan(self):
        _, out, _ = self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertIn("Plan file: none found", out)

    def test_plan_without_checkboxes(self):
        self.write_plan("# Plan\n\nJust prose.\n")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertIn("it has no checkbox steps", out)

    def test_all_steps_done(self):
        self.write_plan("- [x] one\n- [x] two\n")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertIn("All 2 steps are checked off", out)

    def test_run_id_from_environment(self):
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="startup"), env={"AGENT_RUN_ID": "feature x/1"}
        )
        self.assertIn(str(self.run_dir("feature-x-1") / "main.md"), out)
        self.assertIn("AGENT_RUN_ID", out)

    def test_plan_file_from_environment(self):
        self.write_plan(name="docs/plans/alpha.md")
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="startup"),
            env={"AGENT_PLAN_FILE": "docs/plans/alpha.md"},
        )
        self.assertIn(str(self.project / "docs" / "plans" / "alpha.md"), out)
        self.assertIn("1 of 3 steps", out)

    def test_plan_line_in_progress_file_wins(self):
        self.write_plan("- [ ] default plan step\n")
        self.write_plan("- [x] a\n- [ ] working copy step\n", name="work/plan-copy.md")
        main = self.run_dir() / "main.md"
        main.parent.mkdir(parents=True)
        main.write_text("Task: demo\nPlan: `work/plan-copy.md`\n", encoding="utf-8")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="resume"))
        self.assertIn("working copy step", out)
        self.assertNotIn("default plan step", out)

    def test_plan_line_pointing_nowhere_falls_back(self):
        self.write_plan("- [ ] default plan step\n")
        main = self.run_dir() / "main.md"
        main.parent.mkdir(parents=True)
        main.write_text("# Plan: add CSV export\n", encoding="utf-8")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="resume"))
        self.assertIn("default plan step", out)

    def test_absolute_state_dir(self):
        other = self.project / "elsewhere" / "state"
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="startup"), env={"AGENT_STATE_DIR": str(other)}
        )
        self.assertIn(str(other / "sess-1" / "main.md"), out)

    def test_fork_wording(self):
        _, out, _ = self.run_hook(self.payload("SessionStart", source="fork"))
        self.assertIn("new and separate", out)
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="fork"), env={"AGENT_RUN_ID": "shared"}
        )
        self.assertIn("shares the progress file", out)

    def test_task_files_are_listed_with_titles(self):
        tasks = self.run_dir() / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "agent-a.md").write_text("# Task: write parser tests\n", encoding="utf-8")
        (tasks / "agent-b.md").write_text("", encoding="utf-8")
        _, out, _ = self.run_hook(self.payload("SessionStart", source="resume"))
        self.assertIn('agent-a.md ("Task: write parser tests")', out)
        self.assertIn("agent-b.md", out)

    def test_inside_a_subagent_reports_the_side_task_file(self):
        self.write_plan()
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="startup", agent_id="agent-5", agent_type="general-purpose")
        )
        self.assertIn(str(self.run_dir() / "tasks" / "agent-5.md"), out)
        self.assertIn("belongs to the main session only", out)
        self.assertNotIn("Progress file of this session", out)

    def test_agent_type_alone_is_still_a_main_session(self):
        # `claude --agent <name>` sets agent_type on the main session.
        _, out, _ = self.run_hook(self.payload("SessionStart", source="startup", agent_type="reviewer"))
        self.assertIn("Progress file of this session", out)

    def test_non_ascii_plan_titles_survive(self):
        self.write_plan("- [ ] Napiši uputstvo — čćžšđ\n")
        code, out, _ = self.run_hook(self.payload("SessionStart", source="startup"))
        self.assertEqual(code, 0)
        self.assertIn("Napiši uputstvo — čćžšđ", out)


class AfterCompaction(HookCase):
    def test_without_agent_fields_is_role_neutral(self):
        self.write_plan()
        code, out, _ = self.run_hook(self.payload("SessionStart", source="compact"))
        self.assertEqual(code, 0)
        self.assertIn("was just compacted", out)
        self.assertIn("does not say whether this conversation is the main session", out)
        self.assertIn(str(self.run_dir() / "main.md"), out)
        self.assertIn("The plan belongs to the main session", out)
        records = self.log_records()
        self.assertEqual(records[-1]["event"], "SessionStart")
        self.assertEqual(records[-1]["source"], "compact")
        self.assertIsNone(records[-1]["agent_id"])

    def test_with_agent_fields_names_the_side_task_file(self):
        self.write_plan()
        _, out, _ = self.run_hook(
            self.payload("SessionStart", source="compact", agent_id="agent-7", agent_type="general-purpose")
        )
        self.assertIn(str(self.run_dir() / "tasks" / "agent-7.md"), out)
        self.assertIn("belongs to the main session only", out)
        self.assertNotIn("Implement the writer", out)


class SubagentStart(HookCase):
    def test_returns_json_additional_context(self):
        code, out, _ = self.run_hook(
            self.payload("SubagentStart", agent_id="agent-abc123", agent_type="general-purpose")
        )
        self.assertEqual(code, 0)
        data = json.loads(out)
        specific = data["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "SubagentStart")
        context = specific["additionalContext"]
        self.assertIn(str(self.run_dir() / "tasks" / "agent-abc123.md"), context)
        self.assertIn("belongs to the main session only", context)
        self.assertLess(len(context), 10000)

    def test_read_only_and_internal_agents_get_nothing(self):
        for agent_type in ("Explore", "plan", "web-fetch", ""):
            _, out, _ = self.run_hook(
                self.payload("SubagentStart", agent_id="agent-1", agent_type=agent_type)
            )
            self.assertEqual(out, "", agent_type)

    def test_missing_agent_id_gets_nothing(self):
        _, out, _ = self.run_hook(self.payload("SubagentStart", agent_type="general-purpose"))
        self.assertEqual(out, "")

    def test_skip_list_can_be_overridden(self):
        env = {"AGENT_STATE_SKIP_AGENTS": "reviewer"}
        _, out, _ = self.run_hook(
            self.payload("SubagentStart", agent_id="a1", agent_type="Reviewer"), env=env
        )
        self.assertEqual(out, "")
        _, out, _ = self.run_hook(
            self.payload("SubagentStart", agent_id="a1", agent_type="Explore"), env=env
        )
        self.assertIn("additionalContext", out)

    def test_agent_id_cannot_escape_the_tasks_folder(self):
        _, out, _ = self.run_hook(
            self.payload("SubagentStart", agent_id="../../../etc/passwd", agent_type="general-purpose")
        )
        context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(str(self.run_dir() / "tasks" / "etc-passwd.md"), context)

    def test_text_is_identical_on_every_run_for_one_agent(self):
        # Claude Code only re-injects SubagentStart context that the agent
        # does not already hold, so the text must not change between runs.
        payload = self.payload("SubagentStart", agent_id="agent-9", agent_type="general-purpose")
        _, first, _ = self.run_hook(payload)
        tasks = self.run_dir() / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "agent-9.md").write_text("Task: resumed work\n", encoding="utf-8")
        _, second, _ = self.run_hook(payload)
        self.assertEqual(first, second)
        self.assertIn("If that file already exists", first)

    def test_creates_nothing_on_disk(self):
        self.run_hook(self.payload("SubagentStart", agent_id="agent-9", agent_type="general-purpose"))
        self.assertFalse((self.project / ".agent-state").exists())


class PreCompact(HookCase):
    def test_lists_unchecked_steps_with_needs(self):
        self.write_plan()
        code, out, _ = self.run_hook(self.payload("PreCompact", trigger="auto", custom_instructions=None))
        self.assertEqual(code, 0)
        self.assertIn("Instructions for this compaction summary", out)
        self.assertIn("- 2. Implement the writer | needs: field names of `Row`; the delimiter decision", out)
        self.assertIn("- 3. Write the guide | needs: final CLI flags from step 2", out)
        self.assertNotIn("Define the data model", out)
        self.assertIn("MAIN session", out)
        self.assertIn("SIDE TASK", out)
        self.assertIn(str(self.run_dir() / "main.md"), out)
        self.assertFalse(out.lstrip().startswith("{"))

    def test_without_plan_still_gives_general_instructions(self):
        code, out, _ = self.run_hook(self.payload("PreCompact", trigger="manual", custom_instructions="x"))
        self.assertEqual(code, 0)
        self.assertIn("Keep exactly as written", out)
        self.assertIn("SIDE TASK", out)
        self.assertNotIn("MAIN session", out)

    def test_side_task_variant_has_no_plan_steps(self):
        self.write_plan()
        _, out, _ = self.run_hook(
            self.payload("PreCompact", trigger="auto", agent_id="agent-7", agent_type="general-purpose")
        )
        self.assertIn(str(self.run_dir() / "tasks" / "agent-7.md"), out)
        self.assertNotIn("Implement the writer", out)

    def test_huge_plan_stays_under_the_cap(self):
        lines = []
        for number in range(600):
            lines.append("- [ ] step %d %s" % (number, "title " * 20))
            lines.append("  - Needs: %s" % ("detail " * 60))
        self.write_plan("\n".join(lines) + "\n")
        code, out, _ = self.run_hook(self.payload("PreCompact", trigger="auto"))
        self.assertEqual(code, 0)
        self.assertLess(len(out), 10000)
        self.assertIn("- step 0 title", out)
        self.assertIn("more unchecked step(s); see the plan file", out)
        self.assertIn("SIDE TASK", out)

    def test_writes_a_log_record(self):
        self.write_plan()
        self.run_hook(self.payload("PreCompact", trigger="auto", custom_instructions=None))
        record = self.log_records()[-1]
        self.assertEqual(record["event"], "PreCompact")
        self.assertEqual(record["trigger"], "auto")
        self.assertEqual(record["unchecked_steps"], 2)
        self.assertFalse(record["user_instructions_given"])
        self.assertIn("trigger", record["payload_keys"])


class PostCompact(HookCase):
    def test_logs_summary_and_prints_nothing(self):
        code, out, _ = self.run_hook(
            self.payload("PostCompact", trigger="auto", compact_summary="Summary čćž of the work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        record = self.log_records()[-1]
        self.assertEqual(record["event"], "PostCompact")
        self.assertEqual(record["summary"], "Summary čćž of the work")
        self.assertEqual(record["summary_chars"], len("Summary čćž of the work"))
        self.assertIn("compact_summary", record["payload_keys"])

    def test_summary_text_can_be_left_out(self):
        self.run_hook(
            self.payload("PostCompact", trigger="auto", compact_summary="secret"),
            env={"AGENT_STATE_LOG_SUMMARY": "0"},
        )
        record = self.log_records()[-1]
        self.assertNotIn("summary", record)
        self.assertEqual(record["summary_chars"], 6)

    def test_agent_fields_are_recorded_when_present(self):
        self.run_hook(
            self.payload(
                "PostCompact", trigger="auto", compact_summary="s", agent_id="agent-3", agent_type="x"
            )
        )
        record = self.log_records()[-1]
        self.assertEqual(record["agent_id"], "agent-3")

    def test_unwritable_state_folder_does_not_fail(self):
        (self.project / ".agent-state").write_text("a file where a folder should be", encoding="utf-8")
        code, out, _ = self.run_hook(self.payload("PostCompact", trigger="auto", compact_summary="s"))
        self.assertEqual(code, 0)
        self.assertEqual(out, "")


class Robustness(HookCase):
    def test_bad_input_never_fails_or_prints(self):
        for raw in (b"", b"not json", b"[1, 2, 3]", b'"text"', b"\xff\xfe\x00garbage", b"{}"):
            code, out, _ = self.run_hook(None, raw=raw)
            self.assertEqual(code, 0, raw)
            self.assertEqual(out, "", raw)

    def test_unknown_events_are_ignored(self):
        for event in ("PreToolUse", "Stop", "SubagentStop", None, 5):
            code, out, _ = self.run_hook(self.payload(event))
            self.assertEqual(code, 0)
            self.assertEqual(out, "")

    def test_unexpected_field_types_do_not_fail(self):
        payloads = [
            self.payload("SessionStart", source=None),
            self.payload("SessionStart", source=["compact"]),
            self.payload("SubagentStart", agent_id=123, agent_type="general-purpose"),
            self.payload("PreCompact", trigger={"a": 1}, agent_id=["x"]),
            self.payload("PostCompact", compact_summary={"not": "text"}),
            {"hook_event_name": "PreCompact"},
        ]
        for payload in payloads:
            code, _, _ = self.run_hook(payload)
            self.assertEqual(code, 0, payload)
        self.assertFalse((self.project / ".agent-state" / "hook-errors.log").exists())

    def test_missing_session_id_uses_fallback_folder(self):
        _, out, _ = self.run_hook({"hook_event_name": "SessionStart", "source": "startup"})
        self.assertIn(str(self.project / ".agent-state" / "no-session" / "main.md"), out)

    def test_utf8_bom_in_input_is_accepted(self):
        raw = b"\xef\xbb\xbf" + json.dumps(self.payload("SessionStart", source="startup")).encode("utf-8")
        _, out, _ = self.run_hook(None, raw=raw)
        self.assertIn("Agent state", out)

    def test_check_mode_reports_and_writes_nothing(self):
        self.write_plan()
        code, out, _ = self.run_hook(None, raw=b"", args=("--check",))
        self.assertEqual(code, 0)
        self.assertIn("agent_state.py check", out)
        self.assertIn("SessionStart (source=startup)", out)
        self.assertIn("PreCompact (trigger=auto)", out)
        self.assertIn("unchecked steps with a Needs line: 2", out)
        self.assertFalse((self.project / ".agent-state").exists())

    def test_help(self):
        code, out, _ = self.run_hook(None, raw=b"", args=("--help",))
        self.assertEqual(code, 0)
        self.assertIn("AGENT_RUN_ID", out)


@unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "needs a POSIX sh")
class Launcher(HookCase):
    """agent_state.sh picks a working Python and hands stdin to the script."""

    def setUp(self):
        super().setUp()
        self.sh = shutil.which("sh")
        self.bin = self.project / "fake-bin"
        self.bin.mkdir()

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def run_launcher(self, payload, path=None, launcher=LAUNCHER, cwd=None, argv0=None):
        environ = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
        environ["CLAUDE_PROJECT_DIR"] = str(self.project)
        if path is not None:
            environ["PATH"] = path
        result = subprocess.run(
            [self.sh, argv0 or str(launcher)],
            input=json.dumps(payload).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environ,
            cwd=str(cwd or self.project),
            timeout=60,
        )
        return result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")

    def test_same_output_as_calling_the_script_directly(self):
        self.write_plan()
        payload = self.payload("PreCompact", trigger="auto")
        _, direct, _ = self.run_hook(payload)
        code, launched, _ = self.run_launcher(payload)
        self.assertEqual(code, 0)
        self.assertEqual(launched, direct)
        self.assertIn("Implement the writer", launched)

    def test_skips_a_python3_that_only_fails(self):
        # Like the Microsoft Store stub on Windows: on PATH, but exits non-zero.
        self.fake("python3", "exit 49")
        self.fake("python", 'exec "%s" "$@"' % sys.executable)
        code, out, _ = self.run_launcher(
            self.payload("SessionStart", source="startup"), path=str(self.bin)
        )
        self.assertEqual(code, 0)
        # The hook input still reached the script after the failed candidate.
        self.assertIn(str(self.run_dir() / "main.md"), out)

    def test_uses_py_when_it_is_the_only_one(self):
        self.fake("py", 'exec "%s" "$@"' % sys.executable)
        code, out, _ = self.run_launcher(
            self.payload("SessionStart", source="startup"), path=str(self.bin)
        )
        self.assertEqual(code, 0)
        self.assertIn("Agent state", out)

    def test_without_any_python_exits_zero_and_says_so(self):
        self.fake("python3", "exit 49")
        code, out, err = self.run_launcher(
            self.payload("PreCompact", trigger="auto"), path=str(self.bin)
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("no Python 3.8+ found", err)

    def test_works_from_a_folder_with_spaces(self):
        hooks = self.project / "my project" / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        shutil.copy(SCRIPT, hooks / SCRIPT.name)
        shutil.copy(LAUNCHER, hooks / LAUNCHER.name)
        code, out, _ = self.run_launcher(
            self.payload("SessionStart", source="startup"), launcher=hooks / LAUNCHER.name
        )
        self.assertEqual(code, 0)
        self.assertIn("Agent state", out)

    def test_works_when_called_by_bare_name(self):
        code, out, _ = self.run_launcher(
            self.payload("SessionStart", source="startup"),
            cwd=LAUNCHER.parent,
            argv0=LAUNCHER.name,
        )
        self.assertEqual(code, 0)
        self.assertIn("Agent state", out)


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.settings = json.loads(SETTINGS.read_text(encoding="utf-8"))

    def test_all_four_events_run_the_launcher(self):
        hooks = self.settings["hooks"]
        self.assertEqual(
            sorted(hooks), ["PostCompact", "PreCompact", "SessionStart", "SubagentStart"]
        )
        for event, groups in hooks.items():
            self.assertEqual(len(groups), 1, event)
            self.assertNotIn("matcher", groups[0], event)  # no matcher: every source and trigger
            handler = groups[0]["hooks"][0]
            self.assertEqual(handler["type"], "command")
            # Shell form, with the path placeholder in double quotes.
            self.assertNotIn("args", handler)
            self.assertEqual(
                handler["command"], 'sh "${CLAUDE_PROJECT_DIR}/.claude/hooks/agent_state.sh"'
            )
            self.assertLessEqual(handler["timeout"], 60)

    def test_script_and_launcher_exist(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(LAUNCHER.is_file())

    def test_launcher_has_lf_line_endings(self):
        # `sh` cannot run a script with CRLF line endings; .gitattributes
        # keeps LF in Windows checkouts.
        self.assertNotIn(b"\r", LAUNCHER.read_bytes())
        attributes = (REPO / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.sh text eol=lf", attributes)

    def test_state_folder_is_writable_without_prompts(self):
        self.assertIn("Edit(/.agent-state/**)", self.settings["permissions"]["allow"])

    def test_handlers_match_events_in_settings(self):
        self.assertEqual(sorted(agent_state.HANDLERS), sorted(self.settings["hooks"]))


if __name__ == "__main__":
    unittest.main()
