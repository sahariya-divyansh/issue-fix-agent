"""The agent loop.

    messages = [system, issue + candidate files]
    repeat up to max_steps:
        reply = model(messages, tools)
        if reply asks for tools:
            run each tool, append its result
            if it was propose_fix and the patch applies: done
        else:
            nudge once to use the tools, then stop

The model never touches the files directly. It proposes search/replace edits;
the agent applies them in memory, builds a unified diff and checks it with
`git apply --check`. A malformed edit is sent back to the model as a tool
error ("the 'old' text was not found ... closest line is 42: ..."), which is
usually enough for it to correct itself on the next step.
"""

import json
import sys
from dataclasses import asdict, dataclass, field

from .ranking import rank_files
from .tools import TERMINAL_TOOL, TOOLS, parse_edits, run_tool
from .workspace import WorkspaceError

SYSTEM_PROMPT = """You are a careful software engineer triaging a GitHub issue. The repository is checked out and you can explore it with tools.

Your goal: find the cause of the issue and propose a minimal, correct fix.

How to work:
1. Read the issue. Note error messages, file and function names, and expected versus actual behaviour.
2. Use search_code, list_files and read_file to find the relevant code. Candidate files are listed below; they were ranked automatically and can be wrong.
3. Always read the code you are going to change before you change it.
4. Call propose_fix with the smallest change that fixes the issue. Match the existing style. Do not refactor unrelated code. Copy each 'old' snippet exactly from the file, without the line-number prefix.
5. If this is not a bug you can fix in code (a question, a feature that needs a design decision, or missing information), call propose_fix with an empty edits list and explain why in root_cause.

You have a limited number of steps, so search before reading whole files."""

MAX_TOOL_OUTPUT = 12_000


@dataclass
class Step:
    n: int
    tool: str
    arguments: dict
    result_preview: str


@dataclass
class AgentResult:
    status: str                      # fixed | no_fix | no_answer | max_steps
    summary: str = ""
    root_cause: str = ""
    confidence: str = ""
    testing_notes: str = ""
    patch: str = ""
    patch_applies: bool = False
    files_changed: list[str] = field(default_factory=list)
    candidates: list[tuple] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    model: str = ""

    def to_dict(self):
        return asdict(self)


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... [truncated {len(text) - limit} characters]"


def _describe(name, args):
    if name == "read_file":
        rng = f" (lines {args.get('start_line', 1)}-{args.get('end_line', '')})" if args.get("start_line") else ""
        return f"read_file {args.get('path')}{rng}"
    if name == "search_code":
        return f"search_code {args.get('pattern')!r}" + (f" in {args['path_glob']}" if args.get("path_glob") else "")
    if name == "list_files":
        return f"list_files {args.get('pattern')!r}"
    return name


class IssueAgent:
    def __init__(self, llm, max_steps: int = 25, max_fix_attempts: int = 3, verbose: bool = False, log=None):
        self.llm = llm
        self.max_steps = max_steps
        self.max_fix_attempts = max_fix_attempts
        self.verbose = verbose
        self.log = log or (lambda msg: print(msg, file=sys.stderr))

    def first_message(self, issue_text: str, workspace, candidates) -> str:
        lines = [f"Issue:\n\n{issue_text}", "", f"The repository has {len(workspace.files())} files."]
        if candidates:
            lines += ["", "Candidate files (automatic ranking):"]
            lines += [f"- {path} ({reason})" for path, _, reason in candidates]
        lines += ["", "Investigate with the tools, then call propose_fix."]
        return "\n".join(lines)

    def run(self, issue_text: str, workspace) -> AgentResult:
        candidates = rank_files(issue_text, workspace)
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": self.first_message(issue_text, workspace, candidates)}]
        result = AgentResult(status="max_steps", candidates=candidates, model=getattr(self.llm, "model", ""))
        nudged = False
        fix_attempts = 0
        step_no = 0

        for _ in range(self.max_steps):
            reply = self.llm.chat(messages, TOOLS)
            messages.append(reply.message)

            if not reply.tool_calls:
                if nudged:
                    result.status = "no_answer"
                    result.root_cause = reply.content.strip()
                    return result
                messages.append({"role": "user", "content":
                                 "Keep going: use the tools to investigate, and finish by calling propose_fix."})
                nudged = True
                continue

            done = False
            for call in reply.tool_calls:
                step_no += 1
                if call.parse_error:
                    output = f"error: {call.parse_error}. Call the tool again with valid JSON arguments."
                elif call.name == TERMINAL_TOOL:
                    output, done = self._handle_fix(call.arguments, workspace, result)
                    if not done:
                        fix_attempts += 1
                        if fix_attempts >= self.max_fix_attempts:
                            output += " This was the last attempt."
                else:
                    output = run_tool(workspace, call.name, call.arguments)

                result.steps.append(Step(step_no, call.name, call.arguments, output[:300]))
                if self.verbose:
                    status = "ok" if not output.startswith("error") else output[:120]
                    self.log(f"  step {step_no}: {_describe(call.name, call.arguments)} -> {status}")
                messages.append({"role": "tool", "tool_call_id": call.id, "content": _truncate(output)})

            if done:
                return result
            if fix_attempts >= self.max_fix_attempts:
                result.status = "no_fix"
                result.root_cause = result.root_cause or "The model could not produce an edit that applies cleanly."
                return result
        return result

    def _handle_fix(self, args: dict, workspace, result: AgentResult) -> tuple[str, bool]:
        result.summary = str(args.get("summary", "")).strip()
        result.root_cause = str(args.get("root_cause", "")).strip()
        result.confidence = str(args.get("confidence", "")).strip()
        result.testing_notes = str(args.get("testing_notes", "")).strip()
        try:
            edits = parse_edits(args)
            if not edits:
                result.status = "no_fix"
                return "Recorded: no code change proposed.", True
            patch = workspace.build_patch(edits)
        except WorkspaceError as e:
            return f"error: {e} Fix the edit and call propose_fix again.", False

        ok, err = workspace.check_patch(patch)
        if not ok:
            return f"error: the generated patch does not apply: {err}. Re-read the file and try again.", False
        result.status = "fixed"
        result.patch = patch
        result.patch_applies = True
        result.files_changed = sorted({e.path for e in edits})
        return "Fix recorded. The patch applies cleanly.", True


def result_json(result: AgentResult) -> str:
    return json.dumps(result.to_dict(), indent=2, default=str)
