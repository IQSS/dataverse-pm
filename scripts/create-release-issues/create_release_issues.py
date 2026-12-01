#!/usr/bin/env python3
"""Create a GitHub release tracking issue and its sub-issues from a YAML template.

Each sub-issue is created in its own repository, labelled, assigned to the release milestone
and attached to the main issue as a GitHub sub-issue. Issues that already exist in the release
milestone are detected and skipped, and ``--delete`` permanently removes a release's issues.

Usage::

    export GITHUB_TOKEN=...
    python create_release_issues.py 6.9 data/dataverse_release_issues.yaml --dry-run
    python create_release_issues.py 6.9 data/dataverse_release_issues.yaml
    python create_release_issues.py 6.9 data/dataverse_release_issues.yaml --delete

The milestone defaults to the release name; use ``--milestone TITLE`` if it differs.

Requires Python 3.11+, ``requests`` and ``pyyaml``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import requests
import yaml

logger = logging.getLogger("create_release_issues")

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
DEFAULT_LABEL_COLOR = "ededed"

RELEASE_NAME_PLACEHOLDER = "{RELEASE NAME}"
MILESTONE_PLACEHOLDER = "{MILESTONE}"

EXIT_OK = 0
EXIT_FAILURE = 1  # a GitHub operation failed
EXIT_USAGE = 2  # bad template, missing token, bad arguments
EXIT_ABORTED = 3  # the user declined the deletion prompt


# ============================================================================ errors
class TemplateError(ValueError):
    """The template file is missing, malformed or inconsistent."""


class GitHubError(RuntimeError):
    """A GitHub API call failed."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ReleaseIssueError(RuntimeError):
    """A failure that makes it pointless to continue (e.g. the main issue was not created)."""


# ============================================================================ models
class IssueType(StrEnum):
    """Role an issue plays in a release."""

    MAIN = "main_issue"
    SUBISSUE = "subissue"


class Status(StrEnum):
    """What happened (or, in a dry run, would happen) to one issue."""

    PLANNED = "planned"  # dry run: would be created / deleted
    CREATED = "created"
    EXISTS = "exists"  # found already on GitHub, left untouched
    DELETED = "deleted"
    MISSING = "missing"  # delete mode: nothing to delete
    FAILED = "failed"


_REQUIRED_TEXT_FIELDS = ("title", "body", "repository_owner", "repository")
_KNOWN_FIELDS = {*_REQUIRED_TEXT_FIELDS, "issue_type", "labels", "milestone"}


def _text(data: Mapping[str, Any], field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise TemplateError(f"'{field}' is required and must be a non-empty string")
    return value.strip()


def _parse_labels(value: Any) -> tuple[str, ...]:
    """Accept ``"a, b"``, ``["a", "b"]`` or nothing; return clean label names."""
    if value is None:
        return ()
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, list | tuple):
        items = list(value)
    else:
        raise TemplateError("'labels' must be a comma-separated string or a list of strings")
    return tuple(str(item).strip() for item in items if str(item).strip())


@dataclass(frozen=True, slots=True)
class IssueTemplate:
    """One ``issue:`` entry of the YAML template."""

    title: str
    body: str
    issue_type: IssueType
    repository_owner: str
    repository: str
    labels: tuple[str, ...] = ()
    # Always supplied by the command line; accepted in the YAML so templates can carry a
    # ``{MILESTONE}`` placeholder without failing validation.
    milestone: str | None = None

    @property
    def repo_slug(self) -> str:
        return f"{self.repository_owner}/{self.repository}"

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> IssueTemplate:
        """Validate a parsed YAML mapping and build a template, raising :class:`TemplateError`."""
        unknown = sorted(set(data) - _KNOWN_FIELDS)
        if unknown:
            raise TemplateError(f"unknown field(s): {', '.join(map(str, unknown))}")

        raw_type = data.get("issue_type")
        try:
            issue_type = IssueType(str(raw_type))
        except ValueError:
            valid = ", ".join(t.value for t in IssueType)
            raise TemplateError(
                f"'issue_type' must be one of: {valid} (got {raw_type!r})"
            ) from None

        milestone = data.get("milestone")
        if milestone is not None and (not isinstance(milestone, str) or not milestone.strip()):
            raise TemplateError("'milestone' must be a non-empty string when present")

        return cls(
            title=_text(data, "title"),
            body=_text(data, "body"),
            issue_type=issue_type,
            repository_owner=_text(data, "repository_owner"),
            repository=_text(data, "repository"),
            labels=_parse_labels(data.get("labels")),
            milestone=milestone.strip() if milestone else None,
        )


@dataclass(slots=True)
class IssueResult:
    """Outcome for one template. ``error`` is set if the action or the linking failed."""

    title: str
    issue_type: IssueType
    repository: str
    status: Status
    number: int | None = None
    issue_id: int | None = None
    node_id: str | None = None
    url: str | None = None
    linked_to_parent: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not Status.FAILED


# ========================================================================= templates
def load_templates(path: Path) -> list[IssueTemplate]:
    """Parse ``path`` and return validated templates in file order.

    The file must be a YAML list of ``{issue: {...}}`` mappings containing exactly one
    ``main_issue``, and no two entries may share a repository and title. Any invalid entry
    aborts loading: silently skipping one would produce an incomplete release checklist.
    """
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TemplateError(f"Cannot read template file {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise TemplateError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, list) or not raw:
        raise TemplateError(f"{path} must contain a non-empty YAML list of issues")

    templates = [_parse_entry(entry, index) for index, entry in enumerate(raw, start=1)]

    mains = [t for t in templates if t.issue_type is IssueType.MAIN]
    if len(mains) != 1:
        raise TemplateError(f"{path} must define exactly one main_issue (found {len(mains)})")

    seen: set[tuple[str, str]] = set()
    for template in templates:
        key = (template.repo_slug.lower(), template.title)
        if key in seen:
            raise TemplateError(f"Duplicate issue '{template.title}' in {template.repo_slug}")
        seen.add(key)
    return templates


def _parse_entry(entry: Any, index: int) -> IssueTemplate:
    if not isinstance(entry, dict) or not isinstance(entry.get("issue"), dict):
        raise TemplateError(f"Entry {index}: expected a mapping with an 'issue' key")
    try:
        return IssueTemplate.from_mapping(entry["issue"])
    except TemplateError as exc:
        raise TemplateError(f"Entry {index}: {exc}") from exc


def render(template: IssueTemplate, release_name: str, milestone: str) -> IssueTemplate:
    """Return a copy with placeholders in the title/body replaced and milestone set."""

    def fill(text: str) -> str:
        return text.replace(RELEASE_NAME_PLACEHOLDER, release_name).replace(
            MILESTONE_PLACEHOLDER, milestone
        )

    return replace(
        template, title=fill(template.title), body=fill(template.body), milestone=milestone
    )


def render_all(
    templates: list[IssueTemplate], release_name: str, milestone: str
) -> list[IssueTemplate]:
    """Render every template, returning the main issue first and sub-issues after."""
    rendered = [render(t, release_name, milestone) for t in templates]
    mains = [t for t in rendered if t.issue_type is IssueType.MAIN]
    subs = [t for t in rendered if t.issue_type is IssueType.SUBISSUE]
    return mains + subs


# ======================================================================= GitHub client
class GitHubClient:
    """Thin wrapper around :class:`requests.Session` for the GitHub API.

    Uses REST for everything except issue deletion, which only exists in GraphQL.

    Parameters
    ----------
    token:
        A token with permission to create issues, labels and milestones.
    session:
        Optional pre-configured session (used by tests).
    base_url:
        API root; override for GitHub Enterprise Server.
    timeout:
        Per-request timeout in seconds.
    write_delay:
        Seconds to pause after every write. GitHub asks integrations to wait about a second
        between content-creating requests to avoid secondary rate limits.
    """

    def __init__(
        self,
        token: str,
        *,
        session: requests.Session | None = None,
        base_url: str = API_URL,
        timeout: float = 30.0,
        write_delay: float = 1.0,
    ) -> None:
        if not token:
            raise ValueError("A GitHub token is required")
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._write_delay = write_delay
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
            }
        )

    # ------------------------------------------------------------------ plumbing
    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        url = path if path.startswith("http") else f"{self._base_url}{path}"
        try:
            response = self._session.request(method, url, timeout=self._timeout, **kwargs)
        except requests.RequestException as exc:
            raise GitHubError(f"{method} {url} failed: {exc}") from exc

        if not response.ok:
            raise GitHubError(
                f"{method} {url} returned {response.status_code}: {_error_text(response)}",
                status_code=response.status_code,
            )
        if method != "GET" and self._write_delay:
            time.sleep(self._write_delay)
        return response

    def _paginate(self, path: str, params: dict[str, Any] | None = None) -> Iterator[Any]:
        """Yield every item from a paginated list endpoint, following ``Link`` headers."""
        response = self._request("GET", path, params={"per_page": 100, **(params or {})})
        while True:
            yield from response.json()
            next_url = response.links.get("next", {}).get("url")
            if not next_url:
                return
            response = self._request("GET", next_url)

    # ---------------------------------------------------------------- milestones
    def find_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any] | None:
        """Return the milestone titled ``title`` (open or closed), or ``None``."""
        for milestone in self._paginate(f"/repos/{owner}/{repo}/milestones", {"state": "all"}):
            if milestone["title"] == title:
                return milestone  # type: ignore[no-any-return]
        return None

    def create_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any]:
        response = self._request("POST", f"/repos/{owner}/{repo}/milestones", json={"title": title})
        return response.json()  # type: ignore[no-any-return]

    # -------------------------------------------------------------------- labels
    def list_label_names(self, owner: str, repo: str) -> list[str]:
        return [label["name"] for label in self._paginate(f"/repos/{owner}/{repo}/labels")]

    def create_label(
        self, owner: str, repo: str, name: str, color: str = DEFAULT_LABEL_COLOR
    ) -> dict[str, Any]:
        response = self._request(
            "POST", f"/repos/{owner}/{repo}/labels", json={"name": name, "color": color}
        )
        return response.json()  # type: ignore[no-any-return]

    # -------------------------------------------------------------------- issues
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
        """Create an issue. The response includes ``id``, ``number`` and ``html_url``."""
        payload: dict[str, Any] = {"title": title, "body": body}
        if milestone_number is not None:
            payload["milestone"] = milestone_number
        if labels:
            payload["labels"] = labels
        response = self._request("POST", f"/repos/{owner}/{repo}/issues", json=payload)
        return response.json()  # type: ignore[no-any-return]

    def list_milestone_issues(
        self, owner: str, repo: str, milestone_number: int
    ) -> list[dict[str, Any]]:
        """Return every issue (open or closed, pull requests excluded) in a milestone."""
        items = self._paginate(
            f"/repos/{owner}/{repo}/issues", {"milestone": milestone_number, "state": "all"}
        )
        return [item for item in items if "pull_request" not in item]

    def list_sub_issues(self, owner: str, repo: str, parent_number: int) -> list[dict[str, Any]]:
        """Return the sub-issues currently attached to an issue."""
        return list(self._paginate(f"/repos/{owner}/{repo}/issues/{parent_number}/sub_issues"))

    def delete_issue(self, node_id: str) -> None:
        """Permanently delete an issue by its GraphQL ``node_id``. Cannot be undone.

        Needs a token with admin rights on the repository.
        """
        response = self._request(
            "POST",
            f"{self._base_url}/graphql",
            json={
                "query": "mutation($id: ID!) { deleteIssue(input: {issueId: $id}) "
                "{ clientMutationId } }",
                "variables": {"id": node_id},
            },
        )
        errors = response.json().get("errors")
        if errors:
            message = "; ".join(str(e.get("message", e)) for e in errors)
            raise GitHubError(f"GraphQL deleteIssue failed: {message}")

    def add_sub_issue(self, owner: str, repo: str, parent_number: int, sub_issue_id: int) -> None:
        """Attach an existing issue to a parent.

        ``sub_issue_id`` is the issue's numeric REST ``id`` (not its ``number``).
        The sub-issue may live in another repository owned by the same owner.
        """
        self._request(
            "POST",
            f"/repos/{owner}/{repo}/issues/{parent_number}/sub_issues",
            json={"sub_issue_id": sub_issue_id},
        )


def _error_text(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:300]
    message = payload.get("message", "") if isinstance(payload, dict) else str(payload)
    errors = payload.get("errors") if isinstance(payload, dict) else None
    return f"{message} {errors}" if errors else str(message)


# ======================================================================== orchestration
class IssueBackend(Protocol):
    """The subset of :class:`GitHubClient` used by :class:`ReleaseIssueCreator`."""

    def find_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any] | None: ...
    def create_milestone(self, owner: str, repo: str, title: str) -> dict[str, Any]: ...
    def list_label_names(self, owner: str, repo: str) -> list[str]: ...
    def create_label(self, owner: str, repo: str, name: str) -> dict[str, Any]: ...
    def list_milestone_issues(
        self, owner: str, repo: str, milestone_number: int
    ) -> list[dict[str, Any]]: ...
    def list_sub_issues(
        self, owner: str, repo: str, parent_number: int
    ) -> list[dict[str, Any]]: ...
    def create_issue(
        self,
        owner: str,
        repo: str,
        *,
        title: str,
        body: str,
        milestone_number: int | None = None,
        labels: list[str] | None = None,
    ) -> dict[str, Any]: ...
    def add_sub_issue(
        self, owner: str, repo: str, parent_number: int, sub_issue_id: int
    ) -> None: ...
    def delete_issue(self, node_id: str) -> None: ...


class ReleaseIssueCreator:
    """Create or delete a release's issues from rendered templates.

    An issue is considered to *exist* when an issue (not a pull request) with exactly the
    rendered title is in the release milestone of the template's repository.

    Creation: existing issues are left untouched (and attached to the main issue if they are
    not yet); the rest are created. The main issue is handled first and a failure there aborts.
    A failure on one sub-issue is recorded and does not stop the others.

    Deletion: only issues matching a rendered template in the release milestone are deleted,
    sub-issues first, then the main issue.

    Existing issues are looked up once per repository and cached, so a dry run followed by the
    real run on the same instance acts on the same snapshot.
    """

    def __init__(self, backend: IssueBackend) -> None:
        self._backend = backend
        self._milestones: dict[tuple[str, str], int] = {}
        self._labels: dict[tuple[str, str], set[str]] = {}
        self._existing: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}

    # ------------------------------------------------------------- public API
    def create_all(
        self, templates: list[IssueTemplate], *, dry_run: bool = False
    ) -> list[IssueResult]:
        """Create what is missing; return one result per template, main issue first.

        With ``dry_run`` only read requests are made and nothing is written.
        """
        main, subs = _split(templates)
        pending = [t for t in (main, *subs) if self._find_existing(t) is None]
        if not dry_run:
            self._ensure_repository_resources(pending)

        main_result = self._process_main(main, dry_run)
        linked_ids = self._linked_sub_issue_ids(main, main_result)
        results = [main_result]
        for sub in subs:
            results.append(self._process_sub(sub, main, main_result, linked_ids, dry_run))
        return results

    def delete_all(
        self, templates: list[IssueTemplate], *, dry_run: bool = False
    ) -> list[IssueResult]:
        """Delete the release's existing issues; return one result per template, main first.

        With ``dry_run`` nothing is deleted: issues that would be are reported as ``PLANNED``.
        """
        main, subs = _split(templates)
        outcomes: dict[int, IssueResult] = {}
        for template in (*subs, main):  # children before the parent
            outcomes[id(template)] = self._delete_one(template, dry_run)
        return [outcomes[id(t)] for t in (main, *subs)]

    # ------------------------------------------------------------ existence
    def _find_existing(self, template: IssueTemplate) -> dict[str, Any] | None:
        """Return the GitHub issue matching ``template``, or ``None``. Never writes."""
        key = _repo_key(template)
        if key not in self._existing:
            owner, repo = template.repository_owner, template.repository
            assert template.milestone is not None, "templates must be rendered first"
            milestone = self._backend.find_milestone(owner, repo, template.milestone)
            if milestone is None:
                self._existing[key] = {}
            else:
                number = int(milestone["number"])
                self._milestones[key] = number
                issues = self._backend.list_milestone_issues(owner, repo, number)
                self._existing[key] = {issue["title"]: issue for issue in issues}
        return self._existing[key].get(template.title)

    # -------------------------------------------------------------- creation
    def _ensure_repository_resources(self, templates: list[IssueTemplate]) -> None:
        for template in templates:
            self._ensure_milestone(template)
            self._ensure_labels(template)

    def _ensure_milestone(self, template: IssueTemplate) -> int:
        key = _repo_key(template)
        if key not in self._milestones:
            assert template.milestone is not None, "templates must be rendered first"
            logger.info("Creating milestone %r in %s", template.milestone, template.repo_slug)
            milestone = self._backend.create_milestone(
                template.repository_owner, template.repository, template.milestone
            )
            self._milestones[key] = int(milestone["number"])
        return self._milestones[key]

    def _ensure_labels(self, template: IssueTemplate) -> None:
        key = _repo_key(template)
        owner, repo = template.repository_owner, template.repository
        if key not in self._labels:
            self._labels[key] = {n.lower() for n in self._backend.list_label_names(owner, repo)}
        for label in template.labels:
            if label.lower() not in self._labels[key]:
                logger.info("Creating label %r in %s", label, template.repo_slug)
                self._backend.create_label(owner, repo, label)
                self._labels[key].add(label.lower())

    def _process_main(self, main: IssueTemplate, dry_run: bool) -> IssueResult:
        existing = self._find_existing(main)
        if existing is not None:
            logger.info("Main issue already exists: %s", existing["html_url"])
            return _from_github(main, existing, Status.EXISTS)
        if dry_run:
            return _planned(main)
        try:
            return self._create_one(main)
        except GitHubError as exc:
            raise ReleaseIssueError(f"Failed to create main issue '{main.title}': {exc}") from exc

    def _linked_sub_issue_ids(self, main: IssueTemplate, main_result: IssueResult) -> set[int]:
        """Ids of issues already attached to the main issue (empty if it is new)."""
        if main_result.status is not Status.EXISTS or main_result.number is None:
            return set()
        subs = self._backend.list_sub_issues(
            main.repository_owner, main.repository, main_result.number
        )
        return {int(s["id"]) for s in subs}

    def _process_sub(
        self,
        template: IssueTemplate,
        main: IssueTemplate,
        main_result: IssueResult,
        linked_ids: set[int],
        dry_run: bool,
    ) -> IssueResult:
        existing = self._find_existing(template)
        if existing is not None:
            result = _from_github(template, existing, Status.EXISTS)
            if result.issue_id in linked_ids:
                result.linked_to_parent = True
            elif not dry_run:
                self._link(result, main, main_result, "Exists but not linked to the main issue")
            return result

        if dry_run:
            return _planned(template)
        try:
            result = self._create_one(template)
        except GitHubError as exc:
            logger.warning("Failed to create '%s': %s", template.title, exc)
            return _failed(template, str(exc))
        self._link(result, main, main_result, "Created but not linked to the main issue")
        return result

    def _create_one(self, template: IssueTemplate) -> IssueResult:
        data = self._backend.create_issue(
            template.repository_owner,
            template.repository,
            title=template.title,
            body=template.body,
            milestone_number=self._ensure_milestone(template),
            labels=list(template.labels),
        )
        result = _from_github(template, data, Status.CREATED)
        logger.info("Created %s", result.url)
        return result

    def _link(
        self, result: IssueResult, main: IssueTemplate, main_result: IssueResult, failure: str
    ) -> None:
        if main_result.number is None or result.issue_id is None:
            result.error = f"{failure}: parent issue number unknown"
            return
        try:
            self._backend.add_sub_issue(
                main.repository_owner, main.repository, main_result.number, result.issue_id
            )
        except GitHubError as exc:
            logger.warning("%s (%s): %s", failure, result.url, exc)
            result.error = f"{failure}: {exc}"
        else:
            result.linked_to_parent = True

    # -------------------------------------------------------------- deletion
    def _delete_one(self, template: IssueTemplate, dry_run: bool) -> IssueResult:
        existing = self._find_existing(template)
        if existing is None:
            return IssueResult(
                template.title, template.issue_type, template.repo_slug, Status.MISSING
            )
        if dry_run:
            return _from_github(template, existing, Status.PLANNED)
        try:
            self._backend.delete_issue(str(existing["node_id"]))
        except GitHubError as exc:
            logger.warning("Failed to delete %s: %s", existing["html_url"], exc)
            result = _from_github(template, existing, Status.FAILED)
            result.error = str(exc)
            return result
        logger.info("Deleted %s", existing["html_url"])
        return _from_github(template, existing, Status.DELETED)


def plan_issues(templates: list[IssueTemplate]) -> list[IssueResult]:
    """Describe what would be created, without any I/O (existence is not checked)."""
    main, subs = _split(templates)
    return [_planned(t) for t in (main, *subs)]


def _split(templates: list[IssueTemplate]) -> tuple[IssueTemplate, list[IssueTemplate]]:
    mains = [t for t in templates if t.issue_type is IssueType.MAIN]
    if len(mains) != 1:
        raise ReleaseIssueError(f"Exactly one main_issue is required (found {len(mains)})")
    return mains[0], [t for t in templates if t.issue_type is IssueType.SUBISSUE]


def _repo_key(template: IssueTemplate) -> tuple[str, str]:
    return template.repository_owner.lower(), template.repository.lower()


def _planned(template: IssueTemplate) -> IssueResult:
    return IssueResult(template.title, template.issue_type, template.repo_slug, Status.PLANNED)


def _failed(template: IssueTemplate, error: str) -> IssueResult:
    return IssueResult(
        template.title, template.issue_type, template.repo_slug, Status.FAILED, error=error
    )


def _from_github(template: IssueTemplate, data: dict[str, Any], status: Status) -> IssueResult:
    return IssueResult(
        title=template.title,
        issue_type=template.issue_type,
        repository=template.repo_slug,
        status=status,
        number=int(data["number"]),
        issue_id=int(data["id"]),
        node_id=data.get("node_id"),
        url=str(data["html_url"]),
    )


# ============================================================================== CLI
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="create_release_issues.py",
        description=(
            "Create a release tracking issue and its sub-issues from a YAML template. "
            "Issues that already exist in the release milestone are detected and skipped."
        ),
    )
    parser.add_argument("name", help="Release name substituted for {RELEASE NAME} (e.g. 6.9)")
    parser.add_argument("template", type=Path, help="Path to the YAML template")
    parser.add_argument(
        "--milestone",
        help="Milestone title substituted for {MILESTONE}, assigned to every issue and created "
        "if missing (default: the release name)",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Permanently delete the release's existing issues instead of creating them",
    )
    parser.add_argument(
        "--yes", action="store_true", help="Do not ask for confirmation before --delete"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would happen without writing anything. Uses GITHUB_TOKEN, if set, "
        "to check which issues already exist",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="Where to write the JSON results (default: release_<name>[_deleted]_log.json)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Seconds to wait after each GitHub write, to respect rate limits (default: 1.0)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    return parser


def default_log_path(release_name: str, *, deleted: bool = False) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", release_name).strip("_") or "release"
    return Path(f"release_{safe}{'_deleted' if deleted else ''}_log.json")


def write_log(path: Path, results: Sequence[IssueResult]) -> None:
    path.write_text(json.dumps([asdict(r) for r in results], indent=2) + "\n", encoding="utf-8")


def format_results(results: Sequence[IssueResult]) -> str:
    lines: list[str] = []
    for result in results:
        where = result.url or result.repository
        lines.append(f"{result.status.value.upper():<8} {where}: {result.title}")
        if result.error:
            lines.append(f"         {result.error}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    try:
        milestone = args.milestone or args.name
        templates = render_all(load_templates(args.template), args.name, milestone)
    except TemplateError as exc:
        logger.error("%s", exc)
        return EXIT_USAGE

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        if args.dry_run and not args.delete:
            logger.warning("GITHUB_TOKEN is not set: existing issues were not checked")
            print(format_results(plan_issues(templates)))
            return EXIT_OK
        logger.error("Environment variable GITHUB_TOKEN is not set")
        return EXIT_USAGE

    creator = ReleaseIssueCreator(GitHubClient(token, write_delay=args.delay))
    try:
        if args.delete:
            return _run_delete(args, creator, templates)
        return _run_create(args, creator, templates)
    except (ReleaseIssueError, GitHubError) as exc:
        logger.error("%s", exc)
        return EXIT_FAILURE


def _run_create(
    args: argparse.Namespace, creator: ReleaseIssueCreator, templates: list[IssueTemplate]
) -> int:
    results = creator.create_all(templates, dry_run=args.dry_run)
    print(format_results(results))
    if args.dry_run:
        return EXIT_OK
    return _finish(results, args.log_file or default_log_path(args.name))


def _run_delete(
    args: argparse.Namespace, creator: ReleaseIssueCreator, templates: list[IssueTemplate]
) -> int:
    preview = creator.delete_all(templates, dry_run=True)
    print(format_results(preview))
    targets = [r for r in preview if r.status is Status.PLANNED]
    if not targets:
        print("Nothing to delete.")
        return EXIT_OK
    if args.dry_run:
        return EXIT_OK
    if not args.yes and not _confirm(args.name, len(targets)):
        print("Aborted; nothing was deleted.")
        return EXIT_ABORTED
    results = creator.delete_all(templates)
    print(format_results(results))
    return _finish(results, args.log_file or default_log_path(args.name, deleted=True))


def _confirm(release_name: str, count: int) -> bool:
    """Require the release name to be typed back before permanently deleting issues."""
    print(f"\nThis will PERMANENTLY delete {count} issue(s). This cannot be undone.")
    try:
        answer = input(f"Type the release name ({release_name}) to confirm: ")
    except EOFError:
        return False
    return answer.strip() == release_name


def _finish(results: Sequence[IssueResult], log_path: Path) -> int:
    write_log(log_path, results)
    logger.info("Saved results to %s", log_path)
    return EXIT_OK if all(r.ok for r in results) else EXIT_FAILURE


if __name__ == "__main__":
    sys.exit(main())
