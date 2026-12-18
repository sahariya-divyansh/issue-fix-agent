"""Finding the files an issue is probably about, before the model starts looking.

Two signals:
1. Explicit mentions. Stack traces ('File "app/utils.py", line 42'), paths
   with line numbers ("src/x.ts:10") and bare file names in the issue text.
   These are strong evidence and get a large boost.
2. BM25 between the issue text and each file's path + contents. Identifiers
   are split into words (parseConfig -> parse, config; MAX_RETRIES -> max,
   retries) so prose like "config parsing" can match code.

The result seeds the agent's first message, which saves it several
exploratory tool calls on large repositories.
"""

import math
import re
from collections import Counter
from pathlib import Path

_WORD = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+")
_STOP = frozenset("""the a an and or of to in is it this that for on with as be are was when not but
if then else return def class self import from none true false null var let const function new
public private static void int str string get set has have should would could does do can will
there their which what how why issue bug error expected actual instead please thanks using use""".split())


def code_tokens(text: str) -> list[str]:
    out = []
    for raw in re.split(r"[^A-Za-z0-9]+", text):
        for part in _WORD.findall(raw):
            t = part.lower()
            if len(t) > 1 and t not in _STOP:
                out.append(t)
    return out


def mentioned_files(text: str, files: list[str]) -> dict[str, str]:
    """Files the issue text refers to directly, with the reason."""
    found = {}
    by_name: dict[str, list[str]] = {}
    for f in files:
        by_name.setdefault(Path(f).name, []).append(f)

    for m in re.finditer(r'File "([^"]+)", line (\d+)', text):           # Python tracebacks
        _match_path(m.group(1), files, by_name, found, f"stack trace line {m.group(2)}")
    for m in re.finditer(r"([\w./-]+\.[A-Za-z]{1,5}):(\d+)", text):       # path:line
        _match_path(m.group(1), files, by_name, found, f"referenced at line {m.group(2)}")
    for m in re.finditer(r"[\w./-]+\.[A-Za-z]{1,5}\b", text):             # bare paths / names
        _match_path(m.group(0), files, by_name, found, "mentioned in the issue")
    return found


def _match_path(candidate, files, by_name, found, reason):
    candidate = candidate.strip("./")
    for f in files:
        if f == candidate or f.endswith("/" + candidate) or candidate.endswith("/" + f):
            found.setdefault(f, reason)
            return
    for f in by_name.get(Path(candidate).name, []):
        found.setdefault(f, reason)


def rank_files(issue_text: str, workspace, k: int = 8, k1: float = 1.2, b: float = 0.75):
    """Return [(path, score, reason)] for the k most likely files."""
    files = workspace.files()
    if not files:
        return []
    docs = []
    for f in files:
        try:
            content = workspace.read_text(f)[:60_000]
        except Exception:
            content = ""
        # the path is short but very informative, so it counts three times
        docs.append(Counter(code_tokens(f) * 3 + code_tokens(content)))

    n = len(docs)
    lengths = [sum(d.values()) for d in docs]
    avgdl = sum(lengths) / n or 1.0
    df = Counter(t for d in docs for t in d)
    query = set(code_tokens(issue_text))
    scores = []
    for d, dl in zip(docs, lengths):
        s = 0.0
        for t in query:
            tf = d.get(t)
            if tf:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avgdl))
        scores.append(s)

    reasons = {f: "keyword match" for f in files}
    mentioned = mentioned_files(issue_text, files)
    top = max(scores) if scores else 0.0
    for i, f in enumerate(files):
        if f in mentioned:
            scores[i] += top + 10.0
            reasons[f] = mentioned[f]
    order = sorted(range(n), key=lambda i: -scores[i])
    return [(files[i], round(scores[i], 3), reasons[files[i]]) for i in order[:k] if scores[i] > 0]
