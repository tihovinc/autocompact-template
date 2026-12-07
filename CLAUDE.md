# Project instructions

<!-- Template note: the two sections below let long runs survive context
     compaction. Keep them, and add your own project instructions around them. -->

## Agent state

Long work outlives the context window. Whatever a later step needs must be in a file, not only in the conversation.

**Where.** A project hook reports your progress file when you start and again after every compaction:

- Main session: `.agent-state/<run>/main.md`
- Side task (a subagent, a fork, or any agent started by another agent): `.agent-state/<run>/tasks/<agent-id>.md`

Write only your own file. `main.md` belongs to the main session, even if earlier context suggests otherwise (a fork inherits the main session's history). If no path was reported, use the run folder `.agent-state/manual/` with the same layout.

**When.** Update your progress file after each finished plan step or milestone, before you start the next one. If the file already exists when you start, read it before doing anything else. After a compaction, read it again before you continue.

**What.** Keep it short and current. Rewrite stale parts instead of appending a diary.

- First line: the task in one sentence. Main session: add a second line `Plan: <path>` if the plan is not `PLAN.md`.
- Done: finished steps, one line each.
- Decisions: each with its reason. Approaches that failed, each with its reason.
- Interfaces: names, signatures, file paths, commands and terminology that later steps must match.
- Verification: which tests, builds and documentation checks pass, fail or have not run.
- Open issues, and the next action.

**Plan.** Plan steps are checkboxes. The main session ticks a step (`- [x]`) once it is finished and verified. A `Needs:` line under a step says what the step depends on from earlier work. Keep those lines accurate when the plan changes.

**Side tasks.** The main session notes each side task it starts in `main.md` (purpose and progress file) and records the result when the task reports back. A side task names its progress file in its final report.

## Compact Instructions

Write the summary for the agent that continues this conversation.

Keep: the path of this agent's progress file and of the plan; the plan step or side task in progress and its status; decisions with their reasons; failed approaches with their reasons; interfaces, file paths, identifiers, commands and documentation terminology that later steps depend on; verification status; work in progress that is not yet on disk; side tasks still running and their progress files; instructions and constraints from the user.

Drop: raw tool output, contents of files that exist on disk, debugging detail for problems that are solved.
