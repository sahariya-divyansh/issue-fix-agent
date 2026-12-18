"""A checked-out repository the agent can look at, plus patch building and validation.

Every path the model asks for is resolved inside the repository root, so a
request for "../../etc/passwd" is refused rather than read.
"""

import difflib
import fnmatch
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

MAX_FILE_BYTES = 400_000
TEXT_SUFFIXES_BLOCKLIST = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".tar", ".jar",
                           ".so", ".dll", ".exe", ".bin", ".woff", ".woff2", ".ttf", ".pyc", ".lock"}


class WorkspaceError(Exception):
    pass


@dataclass
class Edit:
    path: str
    old: str   # exact text to replace; empty string creates a new file
    new: str


def _git(args, cwd, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise WorkspaceError(f"{self.root} is not a directory")
        self._files = None

    @classmethod
    def clone(cls, url: str, dest, ref: str | None = None) -> "Workspace":
        args = ["clone", "--depth", "1", "--quiet"]
        if ref:
            args += ["--branch", ref]
        result = _git(args + [url, str(dest)], cwd=None, check=False)
        if result.returncode != 0:
            raise WorkspaceError(f"git clone failed: {result.stderr.strip()}")
        return cls(dest)

    # -- reading --------------------------------------------------------------

    def resolve(self, path: str) -> Path:
        p = (self.root / path).resolve()
        if p != self.root and self.root not in p.parents:
            raise WorkspaceError(f"path {path!r} is outside the repository")
        return p

    def files(self) -> list[str]:
        """Tracked files (falls back to a directory walk outside git), minus binaries."""
        if self._files is None:
            res = _git(["ls-files"], self.root, check=False)
            if res.returncode == 0 and res.stdout.strip():
                names = res.stdout.splitlines()
            else:
                names = [str(p.relative_to(self.root)) for p in self.root.rglob("*")
                         if p.is_file() and ".git" not in p.parts]
            self._files = sorted(n for n in names if Path(n).suffix.lower() not in TEXT_SUFFIXES_BLOCKLIST)
        return self._files

    def list_files(self, pattern: str = "*", limit: int = 300) -> str:
        matches = [f for f in self.files() if fnmatch.fnmatch(f, pattern) or fnmatch.fnmatch(Path(f).name, pattern)]
        out = "\n".join(matches[:limit])
        if len(matches) > limit:
            out += f"\n... {len(matches) - limit} more files (use a narrower pattern)"
        return out or f"no files match {pattern!r}"

    def read_text(self, path: str) -> str:
        p = self.resolve(path)
        if not p.is_file():
            raise WorkspaceError(f"file not found: {path}")
        if p.stat().st_size > MAX_FILE_BYTES:
            raise WorkspaceError(f"{path} is too large to read ({p.stat().st_size} bytes)")
        return p.read_text(encoding="utf-8", errors="replace")

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None, max_lines: int = 250) -> str:
        lines = self.read_text(path).splitlines()
        start = max(1, int(start_line))
        end = min(len(lines), int(end_line) if end_line else start + max_lines - 1, start + max_lines - 1)
        body = "\n".join(f"{i:>5}| {lines[i - 1]}" for i in range(start, end + 1))
        note = f"\n... file has {len(lines)} lines; showing {start}-{end}" if end < len(lines) or start > 1 else ""
        return f"{path} (lines {start}-{end} of {len(lines)})\n{body}{note}"

    def search(self, pattern: str, path_glob: str = "*", limit: int = 60) -> str:
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        hits = []
        for f in self.files():
            if not (fnmatch.fnmatch(f, path_glob) or fnmatch.fnmatch(Path(f).name, path_glob)):
                continue
            try:
                text = self.read_text(f)
            except WorkspaceError:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{f}:{n}: {line.strip()[:200]}")
                    if len(hits) >= limit:
                        return "\n".join(hits) + f"\n... stopped at {limit} matches"
        return "\n".join(hits) or f"no matches for {pattern!r}"

    # -- patches --------------------------------------------------------------

    def build_patch(self, edits: list[Edit]) -> str:
        """Apply search/replace edits in memory and return a unified diff.

        Raises WorkspaceError with a message the model can act on when an edit
        doesn't match the file exactly once.
        """
        new_contents: dict[str, str] = {}
        originals: dict[str, str | None] = {}
        for i, e in enumerate(edits, 1):
            if e.path not in new_contents:
                p = self.resolve(e.path)
                originals[e.path] = p.read_text(encoding="utf-8") if p.exists() else None
                new_contents[e.path] = originals[e.path] if originals[e.path] is not None else ""
            current = new_contents[e.path]
            if e.old == "":
                if originals[e.path] is not None:
                    raise WorkspaceError(f"edit {i}: 'old' is empty but {e.path} already exists; "
                                         "copy the exact lines you want to replace into 'old'")
                new_contents[e.path] = e.new
                continue
            count = current.count(e.old)
            if count == 0:
                hint = self._closest(current, e.old)
                raise WorkspaceError(f"edit {i}: the 'old' text was not found in {e.path}. It must match the file "
                                     f"exactly, including indentation.{hint}")
            if count > 1:
                raise WorkspaceError(f"edit {i}: the 'old' text appears {count} times in {e.path}; "
                                     "include more surrounding lines so it is unique")
            new_contents[e.path] = current.replace(e.old, e.new, 1)

        diffs = []
        for path, new in new_contents.items():
            old = originals[path]
            if old == new:
                continue
            diffs.append("".join(difflib.unified_diff(
                (old or "").splitlines(keepends=True), new.splitlines(keepends=True),
                fromfile="/dev/null" if old is None else f"a/{path}", tofile=f"b/{path}",
            )))
        patch = "".join(d if d.endswith("\n") else d + "\n\\ No newline at end of file\n" for d in diffs)
        if not patch:
            raise WorkspaceError("the edits do not change anything")
        return patch

    @staticmethod
    def _closest(text: str, snippet: str) -> str:
        first = snippet.strip().splitlines()[0].strip() if snippet.strip() else ""
        if not first:
            return ""
        lines = [ln.strip() for ln in text.splitlines()]
        close = difflib.get_close_matches(first, lines, n=1, cutoff=0.6)
        if close:
            n = lines.index(close[0]) + 1
            return f" The closest line is line {n}: {close[0]!r}. Read the file again and copy it exactly."
        return ""

    def check_patch(self, patch: str) -> tuple[bool, str]:
        """Does the patch apply cleanly to the checkout? Uses `git apply --check`."""
        res = subprocess.run(["git", "apply", "--check", "--whitespace=nowarn", "-"], cwd=self.root,
                             input=patch, capture_output=True, text=True)
        return res.returncode == 0, res.stderr.strip()

    def apply_patch(self, patch: str) -> None:
        res = subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=self.root,
                             input=patch, capture_output=True, text=True)
        if res.returncode != 0:
            raise WorkspaceError(f"git apply failed: {res.stderr.strip()}")
