import subprocess
import sys

import pytest

from issue_agent.github import parse_issue_ref
from issue_agent.ranking import code_tokens, rank_files
from issue_agent.workspace import Edit, Workspace, WorkspaceError

from conftest import ISSUE


@pytest.mark.parametrize("ref", ["octo/hello-world#42", "https://github.com/octo/hello-world/issues/42",
                                 "github.com/octo/hello-world/issues/42/"])
def test_parse_issue_ref(ref):
    assert parse_issue_ref(ref) == ("octo", "hello-world", 42)


def test_parse_issue_ref_rejects_garbage():
    with pytest.raises(ValueError):
        parse_issue_ref("not a ref")


def test_read_search_and_list(sample_repo):
    ws = Workspace(sample_repo)
    assert "textkit/slug.py" in ws.files()
    out = ws.read_file("textkit/slug.py", 4, 5)
    assert "    4| def slugify" in out and "lines 4-5 of 7" in out
    assert "textkit/slug.py:4: def slugify" in ws.search(r"def slugify")
    assert ws.search("no_such_symbol") == "no matches for 'no_such_symbol'"
    assert ws.list_files("*.py").count(".py") == 4


def test_paths_outside_the_repo_are_refused(sample_repo):
    ws = Workspace(sample_repo)
    with pytest.raises(WorkspaceError, match="outside the repository"):
        ws.read_file("../../etc/passwd")


def test_build_patch_produces_an_applicable_diff(sample_repo):
    ws = Workspace(sample_repo)
    patch = ws.build_patch([Edit("textkit/slug.py", "    return text.strip(sep)\n",
                                 "    return text.strip(sep).lower()\n")])
    assert patch.startswith("--- a/textkit/slug.py\n+++ b/textkit/slug.py\n")
    assert "+    return text.strip(sep).lower()" in patch
    assert ws.check_patch(patch) == (True, "")
    ws.apply_patch(patch)
    out = subprocess.run([sys.executable, "-c", "from textkit.slug import slugify; print(slugify('Hello World!'))"],
                         cwd=sample_repo, capture_output=True, text=True)
    assert out.stdout.strip() == "hello-world"


def test_build_patch_explains_bad_edits(sample_repo):
    ws = Workspace(sample_repo)
    with pytest.raises(WorkspaceError, match="closest line is line 7"):
        ws.build_patch([Edit("textkit/slug.py", "return text.strip(sep )", "x")])
    with pytest.raises(WorkspaceError, match=r"appears \d+ times"):
        ws.build_patch([Edit("textkit/slug.py", "sep", "separator")])
    with pytest.raises(WorkspaceError, match="already exists"):
        ws.build_patch([Edit("textkit/slug.py", "", "overwrite")])


def test_build_patch_can_create_files(sample_repo):
    ws = Workspace(sample_repo)
    patch = ws.build_patch([Edit("textkit/case.py", "", "def upper(s):\n    return s.upper()\n")])
    assert "--- /dev/null" in patch and "+++ b/textkit/case.py" in patch
    assert ws.check_patch(patch)[0]


def test_code_tokens_split_identifiers():
    assert code_tokens("parseConfig MAX_RETRIES http2Client") == ["parse", "config", "max", "retries", "http", "client"]


def test_traceback_file_ranks_first(sample_repo):
    ranked = rank_files(ISSUE, Workspace(sample_repo))
    assert ranked[0][0] == "textkit/slug.py"
    assert ranked[0][2] == "stack trace line 6"


def test_keyword_ranking_without_mentions(sample_repo):
    ranked = rank_files("long lines are not wrapped at the requested width", Workspace(sample_repo))
    assert ranked[0][0] == "textkit/wrap.py"
