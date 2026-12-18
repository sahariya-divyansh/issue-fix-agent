# issue-fix-agent

An LLM agent that reads a GitHub issue, explores the repository on its own, and proposes a fix
as a patch that has already been checked to apply cleanly. It can post its findings as a comment
on the issue, either from your terminal or automatically from a GitHub Actions workflow.

```
$ issue-agent --issue-file issue.md --repo-path textkit
5 files; investigating with scripted-test-model ...
  step 1: search_code 'def slugify' -> ok
  step 2: read_file textkit/slug.py -> ok
  step 3: propose_fix -> error: edit 1: the 'old' text was not found in textkit/slug.py. It must match the file ...
  step 4: propose_fix -> ok
```

and it prints (or posts) a report like [`examples/sample-report.md`](examples/sample-report.md):

> ### Suggested fix for octo/textkit#7: slugify keeps uppercase letters
>
> **Summary.** Lowercase the slug before returning it.
>
> **Root cause.** slugify() replaces separators but never lowercases the text.
>
> **Confidence:** high · **Patch check:** applies cleanly to `main` (`git apply --check`)
>
> ```diff
> --- a/textkit/slug.py
> +++ b/textkit/slug.py
> @@ -4,4 +4,4 @@
>  def slugify(text, sep="-"):
>      """Turn a title like 'Hello World!' into a URL slug like 'hello-world'."""
>      text = re.sub(r"[^A-Za-z0-9]+", sep, text)
> -    return text.strip(sep)
> +    return text.strip(sep).lower()
> ```

(This run uses the test suite's scripted model and sample repository, so it shows the real
output format: progress lines, a rejected first attempt, and the recovery. With a real model and
an issue reference such as `issue-agent owner/repo#123`, the agent first fetches the issue and
clones the repository.)

No agent framework and no SDKs: the tool-calling loop, the GitHub client and the patch logic are
all in this repository, on the Python standard library. It works with any model that supports
OpenAI-style function calling, including local models through Ollama.

## How it works

```mermaid
flowchart TD
    A[issue reference] --> B[GitHub API: title, body, comments]
    A --> C[shallow git clone]
    B --> D[rank files: stack traces, paths, BM25]
    C --> D
    D --> E[system prompt + issue + candidate files]
    E --> F{LLM}
    F -->|search_code / read_file / list_files| G[run tool in the checkout]
    G -->|result| F
    F -->|propose_fix edits| H[apply edits in memory]
    H --> I{old text found exactly once?}
    I -->|no| J[error + closest matching line]
    J --> F
    I -->|yes| K[difflib unified diff]
    K --> L{git apply --check}
    L -->|fails| J
    L -->|ok| M[Markdown report]
    M --> N[stdout / file / issue comment]
```

### 1. Reading the issue

`github.py` fetches the issue and its comments through the REST API (pull requests are
rejected) and turns them into plain text for the prompt. A token is optional for public
repositories and required for posting comments.

### 2. Ranking files before the model starts

On a repository with thousands of files, the model would waste its first several steps
listing directories. `ranking.py` gives it a head start:

- **Explicit mentions win.** Python tracebacks (`File "app/db.py", line 42`), `path:line`
  references and bare file names in the issue are matched against the repository, and those
  files go straight to the top.
- **BM25 for the rest.** Each file is scored against the issue text using its path (counted
  three times) and its contents. Identifiers are split into words first (`parseConfig` -> `parse`,
  `config`; `MAX_RETRIES` -> `max`, `retries`) so that prose like "config parsing fails" can
  match code.

The top candidates are listed in the first message, marked as automatic guesses.

### 3. The tool loop

The model gets four tools, defined as JSON schemas in `tools.py`:

| Tool | What it does |
|---|---|
| `list_files(pattern)` | glob over tracked files (`git ls-files`), binaries filtered out |
| `search_code(pattern, path_glob)` | regex search, returns `file:line: text` |
| `read_file(path, start_line, end_line)` | numbered lines, at most 250 per call |
| `propose_fix(summary, root_cause, edits, confidence, testing_notes)` | ends the run |

`agent.py` is the loop: send the conversation and the tool schemas, run whatever tools the
model asks for, append each result with its `tool_call_id`, repeat. If the model replies in
prose without calling a tool, it gets one nudge. The run stops at `propose_fix`, at the step
limit (default 25), or after three failed fix attempts. Tool output is truncated so one huge
file can't blow the context window. Every path is resolved inside the checkout, so `../..`
is refused.

### 4. Edits instead of diffs

Language models are bad at writing unified diffs by hand: the line numbers and hunk headers
are almost always slightly off, and a diff that doesn't apply is worthless. So the model never
writes a diff. It proposes **search/replace edits**:

```json
{"path": "textkit/slug.py", "old": "    return text.strip(sep)\n", "new": "    return text.strip(sep).lower()\n"}
```

The agent then:

1. checks that each `old` snippet occurs **exactly once** in the file. If it doesn't, the
   model gets a precise error back: "not found, the closest line is line 7: ..." or "appears
   3 times, include more context". It usually corrects itself on the next step.
2. applies the edits in memory and generates the unified diff itself with `difflib`.
3. runs `git apply --check` against the real checkout. Only a patch that passes is reported.

An empty `old` creates a new file. An empty edit list means "analysis only", for questions
or feature requests that aren't a code fix.

## Usage

```bash
pip install git+https://github.com/sahariya-divyansh/issue-fix-agent.git

export LLM_MODEL=qwen2.5-coder:7b          # see "Models" below
export GITHUB_TOKEN=...                    # optional for reading public repos, needed for --post

issue-agent owner/repo#123                           # clone, investigate, print the report
issue-agent https://github.com/owner/repo/issues/123 --out report.md --json result.json
issue-agent owner/repo#123 --repo-path ~/code/repo   # use an existing checkout
issue-agent owner/repo#123 --repo-path . --apply     # also apply the patch locally
issue-agent owner/repo#123 --post                    # comment on the issue
issue-agent --issue-file bug.md --repo-path .        # no GitHub involved at all
```

Exit codes: `0` patch proposed, `2` analysis without a patch, `1` error.

### From Python

```python
from issue_agent import ChatClient, GitHubClient, IssueAgent, Workspace, render

gh = GitHubClient()
issue = gh.get_issue("owner", "repo", 123)
ws = Workspace.clone(gh.clone_url("owner", "repo"), "/tmp/repo")
result = IssueAgent(ChatClient(model="qwen2.5-coder:7b")).run(issue.as_text(), ws)
print(result.status, result.files_changed)
print(render(result, title=issue.title))
```

### Running it on every new issue

[`examples/issue-agent-workflow.yml`](examples/issue-agent-workflow.yml) is a GitHub Actions
workflow for the repository you want watched. It runs on newly opened issues, or when someone
adds an `agent` label, and posts the report as a comment. Set `LLM_BASE_URL` and `LLM_MODEL` as
repository variables and `LLM_API_KEY` as a secret. The job only has `contents: read` and
`issues: write` permissions.

## Models

Any OpenAI-compatible `/chat/completions` endpoint with tool calling works:

| Provider | Settings |
|---|---|
| Ollama (local) | `ollama pull qwen2.5-coder:7b`, `LLM_MODEL=qwen2.5-coder:7b` (default base URL `http://localhost:11434/v1`) |
| Groq | `LLM_BASE_URL=https://api.groq.com/openai/v1`, `LLM_MODEL=llama-3.3-70b-versatile`, `LLM_API_KEY=...` |
| OpenRouter | `LLM_BASE_URL=https://openrouter.ai/api/v1`, `LLM_MODEL=<model id>`, `LLM_API_KEY=...` |
| OpenAI | `LLM_BASE_URL=https://api.openai.com/v1`, `LLM_MODEL=gpt-4o-mini`, `LLM_API_KEY=...` |

Small local models can follow the loop but are hit-and-miss on real bugs. Larger models do
noticeably better at finding root causes. The patch check means a weak model produces "no
fix" rather than a broken patch.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

19 tests, no network or API key needed. A local fake server plays both the GitHub API and the
LLM. The LLM side is scripted: it searches, reads the file, proposes a deliberately wrong edit,
receives the "closest line" error, and proposes a correct one. The tests check the exact
message sequence (tool results matched to `tool_call_id`s), the generated patch, and that after
`--apply` the sample repository's own failing test passes. Other tests cover path traversal,
ambiguous and missing edits, new files, invalid tool-call JSON, the step limit, identifier
splitting and traceback-based ranking.

## Safety notes

- The agent only reads. It never pushes, opens pull requests or runs code from the repository.
  `--apply` changes your local checkout only when you ask for it.
- Issue text is untrusted input, and a malicious issue can try to steer the model. The damage
  is limited to a misleading comment, because the tools are read-only. Still, treat every
  suggestion as a draft for a human to review, which is what the comment footer says.
- Posted comments are clearly labelled as automated.

## Project layout

```
src/issue_agent/
  github.py      issue/comments/default branch/post comment over the REST API
  workspace.py   checkout access, search, edits -> unified diff, git apply --check
  ranking.py     traceback/path mentions + BM25 over code tokens
  tools.py       tool schemas and dispatch
  llm.py         OpenAI-compatible chat client with tool calls
  agent.py       the loop
  report.py      Markdown report / comment
  cli.py         the issue-agent command
examples/        GitHub Actions workflow, sample report
tests/           fake GitHub + scripted LLM, sample buggy repository
```

## License

MIT
