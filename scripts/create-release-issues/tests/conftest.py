"""Shared fixtures and a fake GitHub backend."""

from __future__ import annotations

from itertools import count
from pathlib import Path
from typing import Any

import pytest

from create_release_issues import GitHubError, IssueTemplate

REPO_ROOT = Path(__file__).resolve().parents[1]
DATAVERSE_TEMPLATE = REPO_ROOT / "data" / "dataverse_release_issues.yaml"


def make_template(**overrides: Any) -> IssueTemplate:
    values: dict[str, Any] = {
        "title": "Release 1.0: thing",
        "body": "body",
        "issue_type": "subissue",
        "repository_owner": "acme",
        "repository": "app",
        "labels": "Release, Size: 3",
        "milestone": "1.0",
    }
    values.update(overrides)
    return IssueTemplate.from_mapping(values)


@pytest.fixture
def main_template() -> IssueTemplate:
    return make_template(title="Release 1.0: tracking", issue_type="main_issue", repository="pm")


@pytest.fixture
def sub_templates() -> list[IssueTemplate]:
    return [
        make_template(title="Release 1.0: a", repository="app"),
        make_template(title="Release 1.0: b", repository="pm", labels="Release"),
    ]


class FakeBackend:
    """In-memory stand-in for :class:`GitHubClient` that records every call."""

    def __init__(
        self,
        milestones: dict[tuple[str, str], int] | None = None,
        labels: dict[tuple[str, str], list[str]] | None = None,
        fail_issue_titles: set[str] | None = None,
        fail_link_for: set[int] | None = None,
        fail_delete_for: set[str] | None = None,
    ) -> None:
        self.milestones = milestones or {}
        self.labels = labels or {}
        self.fail_issue_titles = fail_issue_titles or set()
        self.fail_link_for = fail_link_for or set()
        self.fail_delete_for = fail_delete_for or set()
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.issues: list[dict[str, Any]] = []
        self.links: dict[tuple[str, int], set[int]] = {}
        self.deleted: list[str] = []
        self._numbers = count(1)
        self._ids = count(9000)

    # -- test setup helpers
    def seed_issue(
        self, repo: str, title: str, milestone: str = "1.0", **extra: Any
    ) -> dict[str, Any]:
        """Pre-populate GitHub with an issue; creates the milestone if needed."""
        number_ms = self.milestones.setdefault((repo, milestone), 50 + len(self.milestones))
        issue = self._new_issue("acme", repo, title, number_ms)
        issue.update(extra)
        return issue

    def seed_link(self, parent_repo: str, parent_number: int, issue_id: int) -> None:
        self.links.setdefault((parent_repo, parent_number), set()).add(issue_id)

    def _new_issue(
        self, owner: str, repo: str, title: str, milestone: int | None
    ) -> dict[str, Any]:
        number = next(self._numbers)
        issue = {
            "number": number,
            "id": next(self._ids),
            "node_id": f"NODE{number}",
            "title": title,
            "html_url": f"https://github.com/{owner}/{repo}/issues/{number}",
            "repo": repo,
            "milestone_number": milestone,
        }
        self.issues.append(issue)
        return issue

    # -- backend API
    def find_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any] | None:
        self.calls.append(("find_milestone", (owner, repo, title)))
        number = self.milestones.get((repo, title))
        return {"number": number, "title": title} if number else None

    def create_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any]:
        self.calls.append(("create_milestone", (owner, repo, title)))
        number = 100 + len(self.milestones)
        self.milestones[(repo, title)] = number
        return {"number": number, "title": title}

    def list_label_names(self, owner: str, repo: str) -> list[str]:
        self.calls.append(("list_label_names", (owner, repo)))
        return list(self.labels.get((owner, repo), []))

    def create_label(self, owner: str, repo: str, name: str) -> dict[str, Any]:
        self.calls.append(("create_label", (owner, repo, name)))
        return {"name": name}

    def list_milestone_issues(
        self, owner: str, repo: str, milestone_number: int
    ) -> list[dict[str, Any]]:
        self.calls.append(("list_milestone_issues", (owner, repo, milestone_number)))
        return [
            i
            for i in self.issues
            if i["repo"] == repo and i["milestone_number"] == milestone_number
        ]

    def list_sub_issues(self, owner: str, repo: str, parent_number: int) -> list[dict[str, Any]]:
        self.calls.append(("list_sub_issues", (owner, repo, parent_number)))
        return [{"id": i} for i in self.links.get((repo, parent_number), set())]

    def create_issue(
        self,
        owner: str,
        repo: str,
        *,
        title: str,
        body: str,
        milestone_number: int | None = None,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("create_issue", (owner, repo, title, milestone_number, labels)))
        if title in self.fail_issue_titles:
            raise GitHubError("boom", status_code=422)
        return self._new_issue(owner, repo, title, milestone_number)

    def add_sub_issue(self, owner: str, repo: str, parent_number: int, sub_issue_id: int) -> None:
        self.calls.append(("add_sub_issue", (owner, repo, parent_number, sub_issue_id)))
        if sub_issue_id in self.fail_link_for:
            raise GitHubError("cannot link", status_code=422)
        self.seed_link(repo, parent_number, sub_issue_id)

    def delete_issue(self, node_id: str) -> None:
        self.calls.append(("delete_issue", (node_id,)))
        if node_id in self.fail_delete_for:
            raise GitHubError("forbidden", status_code=403)
        self.deleted.append(node_id)
        self.issues = [i for i in self.issues if i["node_id"] != node_id]

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def writes(self) -> list[str]:
        write_names = {
            "create_milestone",
            "create_label",
            "create_issue",
            "add_sub_issue",
            "delete_issue",
        }
        return [n for n in self.names() if n in write_names]
