"""A small GitHub REST client: just the calls the agent needs."""

import os
import re
from dataclasses import dataclass, field

from .http import request_json

API = "https://api.github.com"


@dataclass
class Issue:
    owner: str
    repo: str
    number: int
    title: str
    body: str
    url: str
    state: str = "open"
    labels: list[str] = field(default_factory=list)
    comments: list[dict] = field(default_factory=list)  # [{"author": ..., "body": ...}]

    @property
    def full_repo(self) -> str:
        return f"{self.owner}/{self.repo}"

    def as_text(self, max_comments: int = 10) -> str:
        parts = [f"# {self.title}", "", self.body.strip() or "(no description)"]
        for c in self.comments[:max_comments]:
            parts += ["", f"--- comment by {c['author']} ---", c["body"].strip()]
        return "\n".join(parts)


_REF = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:github\.com/)?(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?"
    r"(?:#|/issues/)(?P<number>\d+)/?$"
)


def parse_issue_ref(ref: str) -> tuple[str, str, int]:
    """Accepts owner/repo#123 or https://github.com/owner/repo/issues/123."""
    m = _REF.match(ref.strip())
    if not m:
        raise ValueError(f"not an issue reference: {ref!r} (use owner/repo#123 or an issue URL)")
    return m["owner"], m["repo"], int(m["number"])


class GitHubClient:
    def __init__(self, token: str | None = None, api_url: str | None = None):
        self.token = token if token is not None else os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        self.api = (api_url or os.getenv("GITHUB_API_URL") or API).rstrip("/")

    def _headers(self):
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _get(self, path):
        return request_json("GET", f"{self.api}{path}", headers=self._headers())

    def get_issue(self, owner: str, repo: str, number: int) -> Issue:
        data = self._get(f"/repos/{owner}/{repo}/issues/{number}")
        if "pull_request" in data:
            raise ValueError(f"{owner}/{repo}#{number} is a pull request, not an issue")
        comments = []
        if data.get("comments"):
            raw = self._get(f"/repos/{owner}/{repo}/issues/{number}/comments?per_page=50")
            comments = [{"author": c["user"]["login"], "body": c.get("body") or ""} for c in raw]
        return Issue(
            owner=owner, repo=repo, number=number, title=data["title"], body=data.get("body") or "",
            url=data["html_url"], state=data["state"], labels=[lb["name"] for lb in data.get("labels", [])],
            comments=comments,
        )

    def default_branch(self, owner: str, repo: str) -> str:
        return self._get(f"/repos/{owner}/{repo}")["default_branch"]

    def clone_url(self, owner: str, repo: str) -> str:
        if self.api == API:
            return f"https://github.com/{owner}/{repo}.git"
        return self._get(f"/repos/{owner}/{repo}")["clone_url"]

    def post_comment(self, owner: str, repo: str, number: int, body: str) -> str:
        if not self.token:
            raise RuntimeError("posting a comment needs a token: set GITHUB_TOKEN")
        data = request_json("POST", f"{self.api}/repos/{owner}/{repo}/issues/{number}/comments",
                            {"body": body}, headers=self._headers())
        return data["html_url"]
