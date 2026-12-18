"""issue-agent: read a GitHub issue, investigate the code, suggest a fix.

    issue-agent owner/repo#123
    issue-agent https://github.com/owner/repo/issues/123 --post
    issue-agent owner/repo#123 --repo-path ~/code/repo          # use an existing checkout
    issue-agent --issue-file bug.md --repo-path .               # no GitHub at all
"""

import argparse
import sys
import tempfile
from pathlib import Path

from .agent import IssueAgent, result_json
from .github import GitHubClient, parse_issue_ref
from .http import HTTPError
from .llm import ChatClient
from .report import render
from .workspace import Workspace, WorkspaceError


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="issue-agent", description="Suggest a fix for a GitHub issue.")
    p.add_argument("issue", nargs="?", help="owner/repo#123 or an issue URL")
    p.add_argument("--issue-file", help="read the issue from a local text/markdown file instead of GitHub")
    p.add_argument("--repo-path", help="use this checkout instead of cloning")
    p.add_argument("--ref", help="branch or tag to clone (default: the repository's default branch)")
    p.add_argument("--model", help="model name (default: $LLM_MODEL)")
    p.add_argument("--max-steps", type=int, default=25)
    p.add_argument("--post", action="store_true", help="post the report as an issue comment (needs GITHUB_TOKEN)")
    p.add_argument("--out", help="write the Markdown report to this file")
    p.add_argument("--json", dest="json_out", help="write the full result (steps, patch) as JSON")
    p.add_argument("--apply", action="store_true", help="apply the patch to --repo-path")
    p.add_argument("-q", "--quiet", action="store_true")
    args = p.parse_args(argv)

    if not args.issue and not args.issue_file:
        p.error("give an issue reference or --issue-file")
    if args.issue_file and not args.repo_path:
        p.error("--issue-file needs --repo-path")
    if args.apply and not args.repo_path:
        p.error("--apply only works with --repo-path (a temporary clone would be thrown away)")

    log = (lambda m: None) if args.quiet else (lambda m: print(m, file=sys.stderr))
    gh = GitHubClient()
    try:
        if args.issue_file:
            issue_text = Path(args.issue_file).read_text(encoding="utf-8")
            title, ref, issue = issue_text.strip().splitlines()[0].lstrip("# "), "", None
        else:
            owner, repo, number = parse_issue_ref(args.issue)
            issue = gh.get_issue(owner, repo, number)
            issue_text, title, ref = issue.as_text(), issue.title, f"{owner}/{repo}#{number}"
            log(f"issue {ref}: {title} ({issue.state}, {len(issue.comments)} comments)")

        with tempfile.TemporaryDirectory(prefix="issue-agent-") as tmp:
            if args.repo_path:
                ws, base = Workspace(args.repo_path), args.ref or ""
            else:
                base = args.ref or gh.default_branch(issue.owner, issue.repo)
                log(f"cloning {issue.full_repo} ({base}) ...")
                ws = Workspace.clone(gh.clone_url(issue.owner, issue.repo), Path(tmp) / "repo", base)
            log(f"{len(ws.files())} files; investigating with {args.model or ChatClient().model} ...")

            agent = IssueAgent(ChatClient(model=args.model), max_steps=args.max_steps, verbose=not args.quiet, log=log)
            result = agent.run(issue_text, ws)
            report = render(result, title=title, ref=ref, base=base)
            if args.apply and result.patch:
                ws.apply_patch(result.patch)
                log(f"applied the patch to {args.repo_path}")

        print(report)
        if args.out:
            Path(args.out).write_text(report + "\n", encoding="utf-8")
        if args.json_out:
            Path(args.json_out).write_text(result_json(result), encoding="utf-8")
        if args.post:
            if issue is None:
                p.error("--post needs a GitHub issue reference")
            url = gh.post_comment(issue.owner, issue.repo, issue.number, report)
            log(f"posted: {url}")
        return 0 if result.status == "fixed" else 2
    except (HTTPError, WorkspaceError, ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
