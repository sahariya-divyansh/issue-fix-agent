import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

SLUG_PY = '''import re


def slugify(text, sep="-"):
    """Turn a title like 'Hello World!' into a URL slug like 'hello-world'."""
    text = re.sub(r"[^A-Za-z0-9]+", sep, text)
    return text.strip(sep)
'''

WRAP_PY = '''def wrap(text, width=80):
    """Greedy word wrap."""
    lines, line = [], ""
    for word in text.split():
        if len(line) + len(word) + 1 > width and line:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        lines.append(line)
    return lines
'''

TEST_PY = '''from textkit.slug import slugify


def test_slugify_lowercases():
    assert slugify("Hello World!") == "hello-world"
'''

ISSUE = """# slugify keeps uppercase letters

`slugify("Hello World!")` returns `"Hello-World"` but the docstring says it should be `"hello-world"`.

Traceback from our blog build:

  File "textkit/slug.py", line 6, in slugify
"""


@pytest.fixture
def sample_repo(tmp_path):
    root = tmp_path / "repo"
    (root / "textkit").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "textkit" / "__init__.py").write_text("")
    (root / "textkit" / "slug.py").write_text(SLUG_PY)
    (root / "textkit" / "wrap.py").write_text(WRAP_PY)
    (root / "tests" / "test_slug.py").write_text(TEST_PY)
    (root / "README.md").write_text("# textkit\n\nSmall text helpers: slugify and wrap.\n")
    for cmd in (["init", "-q"], ["add", "."],
                ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init"]):
        subprocess.run(["git", *cmd], cwd=root, check=True)
    return root


class FakeServer:
    """Tiny HTTP server: routes[(method, path)] = handler(body) -> (status, json)."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                path = self.path.split("?")[0]
                server.requests.append({"method": method, "path": path, "body": body,
                                        "headers": dict(self.headers)})
                handler = server.routes.get((method, path))
                status, payload = handler(body) if handler else (404, {"message": "Not Found"})
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.close()


def tool_call(name, args, call_id):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def scripted_llm(server, replies):
    """Serve the given assistant messages in order from /v1/chat/completions."""
    queue = list(replies)

    def handler(body):
        msg = queue.pop(0) if queue else {"role": "assistant", "content": "done"}
        return 200, {"choices": [{"message": msg}]}

    server.routes[("POST", "/v1/chat/completions")] = handler
    return f"{server.url}/v1"
