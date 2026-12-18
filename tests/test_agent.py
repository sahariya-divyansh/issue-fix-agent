import json
import subprocess
import sys

from issue_agent import ChatClient, GitHubClient, IssueAgent, Workspace, render
from issue_agent.cli import main

from conftest import ISSUE, scripted_llm, tool_call

GOOD_FIX = {
    "summary": "Lowercase the slug before returning it.",
    "root_cause": "slugify() replaces separators but never lowercases the text.",
    "edits": [{"path": "textkit/slug.py", "old": "    return text.strip(sep)\n",
               "new": "    return text.strip(sep).lower()\n"}],
    "confidence": "high",
    "testing_notes": "Run pytest tests/test_slug.py",
}


def investigation_script():
    bad_fix = dict(GOOD_FIX, edits=[{"path": "textkit/slug.py", "old": "return text.strip( sep)", "new": "x"}])
    return [
        {"role": "assistant", "content": None,
         "tool_calls": [tool_call("search_code", {"pattern": "def slugify"}, "c1")]},
        {"role": "assistant", "content": "",
         "tool_calls": [tool_call("read_file", {"path": "textkit/slug.py"}, "c2")]},
        {"role": "assistant", "content": "", "tool_calls": [tool_call("propose_fix", bad_fix, "c3")]},
        {"role": "assistant", "content": "", "tool_calls": [tool_call("propose_fix", GOOD_FIX, "c4")]},
    ]


def test_agent_investigates_recovers_from_a_bad_edit_and_fixes(sample_repo, server):
    base_url = scripted_llm(server, investigation_script())
    agent = IssueAgent(ChatClient(model="fake", base_url=base_url))
    result = agent.run(ISSUE, Workspace(sample_repo))

    assert result.status == "fixed" and result.patch_applies
    assert result.files_changed == ["textkit/slug.py"]
    assert "+    return text.strip(sep).lower()" in result.patch
    assert [s.tool for s in result.steps] == ["search_code", "read_file", "propose_fix", "propose_fix"]

    calls = [r["body"] for r in server.requests if r["path"] == "/v1/chat/completions"]
    assert len(calls) == 4
    first = calls[0]["messages"]
    assert first[0]["role"] == "system"
    assert "textkit/slug.py (stack trace line 6)" in first[1]["content"]
    assert {t["function"]["name"] for t in calls[0]["tools"]} == {"list_files", "search_code", "read_file", "propose_fix"}

    # every tool result answers the right call, and the bad edit came back as an actionable error
    last = calls[-1]["messages"]
    tool_msgs = [m for m in last if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2", "c3"]
    assert "textkit/slug.py:4: def slugify" in tool_msgs[0]["content"]
    assert "closest line is line 7" in tool_msgs[2]["content"]


def test_agent_nudges_once_then_gives_up(sample_repo, server):
    base_url = scripted_llm(server, [{"role": "assistant", "content": "I think it is the regex."},
                                     {"role": "assistant", "content": "Still the regex."}])
    result = IssueAgent(ChatClient(base_url=base_url)).run(ISSUE, Workspace(sample_repo))
    assert result.status == "no_answer" and result.root_cause == "Still the regex."
    nudge = server.requests[1]["body"]["messages"][-1]
    assert nudge["role"] == "user" and "propose_fix" in nudge["content"]


def test_agent_records_analysis_without_edits(sample_repo, server):
    analysis = {"summary": "Not a bug.", "root_cause": "This is a feature request for unicode support.",
                "edits": [], "confidence": "medium"}
    base_url = scripted_llm(server, [{"role": "assistant", "content": "",
                                      "tool_calls": [tool_call("propose_fix", analysis, "c1")]}])
    result = IssueAgent(ChatClient(base_url=base_url)).run(ISSUE, Workspace(sample_repo))
    assert result.status == "no_fix" and not result.patch
    assert "Analysis (no code change proposed)" in render(result)


def test_invalid_tool_arguments_are_reported_back(sample_repo, server):
    broken = {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{not json"}}
    base_url = scripted_llm(server, [{"role": "assistant", "content": "", "tool_calls": [broken]},
                                     {"role": "assistant", "content": "",
                                      "tool_calls": [tool_call("propose_fix", GOOD_FIX, "c2")]}])
    result = IssueAgent(ChatClient(base_url=base_url)).run(ISSUE, Workspace(sample_repo))
    assert result.status == "fixed"
    tool_msg = [m for m in server.requests[1]["body"]["messages"] if m["role"] == "tool"][0]
    assert tool_msg["content"].startswith("error: invalid JSON")


def test_step_limit(sample_repo, server):
    loop = [{"role": "assistant", "content": "", "tool_calls": [tool_call("list_files", {"pattern": "*"}, f"c{i}")]}
            for i in range(5)]
    base_url = scripted_llm(server, loop)
    result = IssueAgent(ChatClient(base_url=base_url), max_steps=3).run(ISSUE, Workspace(sample_repo))
    assert result.status == "max_steps" and len(result.steps) == 3


def test_github_client_reads_issue_and_posts_comment(server):
    server.routes[("GET", "/repos/octo/textkit/issues/7")] = lambda _: (200, {
        "title": "slugify keeps uppercase", "body": "see title", "html_url": "https://github.com/octo/textkit/issues/7",
        "state": "open", "labels": [{"name": "bug"}], "comments": 1})
    server.routes[("GET", "/repos/octo/textkit/issues/7/comments")] = lambda _: (200, [
        {"user": {"login": "maintainer"}, "body": "Confirmed on main."}])
    server.routes[("POST", "/repos/octo/textkit/issues/7/comments")] = lambda body: (201, {
        "html_url": "https://github.com/octo/textkit/issues/7#issuecomment-1"})

    gh = GitHubClient(token="t0ken", api_url=server.url)
    issue = gh.get_issue("octo", "textkit", 7)
    assert issue.labels == ["bug"] and issue.comments == [{"author": "maintainer", "body": "Confirmed on main."}]
    assert "--- comment by maintainer ---" in issue.as_text()

    url = gh.post_comment("octo", "textkit", 7, "report body")
    assert url.endswith("issuecomment-1")
    post = server.requests[-1]
    assert post["body"] == {"body": "report body"} and post["headers"]["Authorization"] == "Bearer t0ken"


def test_cli_end_to_end_with_local_issue(sample_repo, server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLM_BASE_URL", scripted_llm(server, investigation_script()))
    issue_file = tmp_path / "issue.md"
    issue_file.write_text(ISSUE)
    report_file, json_file = tmp_path / "report.md", tmp_path / "result.json"

    code = main(["--issue-file", str(issue_file), "--repo-path", str(sample_repo), "--apply", "-q",
                 "--out", str(report_file), "--json", str(json_file)])
    assert code == 0
    report = report_file.read_text()
    assert "### Suggested fix" in report and "```diff" in report and "applies cleanly" in report
    assert json.loads(json_file.read_text())["status"] == "fixed"

    # --apply changed the checkout, and the repository's own test now passes
    test = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_slug.py"], cwd=sample_repo,
                          capture_output=True, text=True)
    assert test.returncode == 0, test.stdout
