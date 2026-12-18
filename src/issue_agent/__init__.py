"""An agent that reads a GitHub issue, explores the repository and proposes a validated patch."""

from .agent import AgentResult, IssueAgent
from .github import GitHubClient, Issue, parse_issue_ref
from .llm import ChatClient
from .report import render
from .workspace import Edit, Workspace, WorkspaceError

__version__ = "0.1.0"
__all__ = ["IssueAgent", "AgentResult", "GitHubClient", "Issue", "parse_issue_ref", "ChatClient",
           "render", "Edit", "Workspace", "WorkspaceError"]
