"""The tools the model can call, as JSON schemas plus the code that runs them."""

from .workspace import Edit, WorkspaceError


def _fn(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False},
    }}


TOOLS = [
    _fn("list_files", "List files in the repository whose path or name matches a glob pattern.",
        {"pattern": {"type": "string", "description": "glob such as '*.py', 'src/*', '*config*'"}},
        ["pattern"]),
    _fn("search_code", "Search file contents with a regular expression. Returns file:line: text for each match.",
        {"pattern": {"type": "string", "description": "regular expression, e.g. 'def parse_' or 'MAX_RETRIES'"},
         "path_glob": {"type": "string", "description": "only search files matching this glob (default all)"}},
        ["pattern"]),
    _fn("read_file", "Read a file with line numbers. Read before proposing edits to it.",
        {"path": {"type": "string"},
         "start_line": {"type": "integer", "description": "first line (default 1)"},
         "end_line": {"type": "integer", "description": "last line (default start + 250)"}},
        ["path"]),
    _fn("propose_fix", (
        "Finish by proposing a fix. Each edit replaces an exact snippet of a file with new text. "
        "'old' must be copied character for character from the file (without the line-number prefix "
        "that read_file shows) and must occur exactly once. Use an empty 'old' only to create a new file. "
        "If you cannot find a fix, call this with no edits and explain why in root_cause."),
        {"summary": {"type": "string", "description": "one or two sentences: what the fix does"},
         "root_cause": {"type": "string", "description": "why the bug happens, pointing at the code"},
         "edits": {"type": "array", "items": {
             "type": "object",
             "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
             "required": ["path", "old", "new"], "additionalProperties": False}},
         "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
         "testing_notes": {"type": "string", "description": "how a maintainer can verify the fix"}},
        ["summary", "root_cause", "edits", "confidence"]),
]

TERMINAL_TOOL = "propose_fix"


def run_tool(workspace, name: str, args: dict) -> str:
    """Execute a read-only tool and return its text result (errors are returned, not raised)."""
    try:
        if name == "list_files":
            return workspace.list_files(args.get("pattern") or "*")
        if name == "search_code":
            return workspace.search(args["pattern"], args.get("path_glob") or "*")
        if name == "read_file":
            return workspace.read_file(args["path"], args.get("start_line") or 1, args.get("end_line"))
        return f"error: unknown tool {name!r}"
    except KeyError as e:
        return f"error: missing argument {e}"
    except WorkspaceError as e:
        return f"error: {e}"


def parse_edits(args: dict) -> list[Edit]:
    edits = []
    for e in args.get("edits") or []:
        if not isinstance(e, dict) or "path" not in e:
            raise WorkspaceError("each edit needs 'path', 'old' and 'new'")
        edits.append(Edit(path=str(e["path"]).lstrip("/"), old=str(e.get("old", "")), new=str(e.get("new", ""))))
    return edits
