import dataclasses

import pytest

from create_release_issues import IssueResult, IssueTemplate, IssueType, Status, TemplateError

from .conftest import make_template

BASE = {
    "title": "t",
    "body": "b",
    "issue_type": "subissue",
    "repository_owner": "o",
    "repository": "r",
}


def test_labels_string_is_split_and_stripped() -> None:
    t = make_template(labels="Release, Dataverse Project,  Size: 50 ,")
    assert t.labels == ("Release", "Dataverse Project", "Size: 50")


def test_labels_list_is_accepted_and_cleaned() -> None:
    assert make_template(labels=[" a ", "", "b"]).labels == ("a", "b")


def test_labels_default_to_empty() -> None:
    assert IssueTemplate.from_mapping(BASE).labels == ()


def test_labels_wrong_type_rejected() -> None:
    with pytest.raises(TemplateError, match="labels"):
        make_template(labels=5)


@pytest.mark.parametrize("field", ["title", "body", "repository_owner", "repository"])
@pytest.mark.parametrize("bad", ["   ", None, 7])
def test_required_text_fields_must_be_non_blank_strings(field: str, bad: object) -> None:
    with pytest.raises(TemplateError, match=field):
        IssueTemplate.from_mapping({**BASE, field: bad})


@pytest.mark.parametrize("field", ["title", "body", "repository_owner", "repository", "issue_type"])
def test_missing_required_fields(field: str) -> None:
    data = {k: v for k, v in BASE.items() if k != field}
    with pytest.raises(TemplateError, match=field):
        IssueTemplate.from_mapping(data)


def test_text_is_stripped() -> None:
    assert IssueTemplate.from_mapping({**BASE, "title": "  hi  "}).title == "hi"


def test_unknown_issue_type_rejected() -> None:
    with pytest.raises(TemplateError, match="issue_type"):
        IssueTemplate.from_mapping({**BASE, "issue_type": "epic"})


def test_unknown_field_rejected() -> None:
    with pytest.raises(TemplateError, match="assignee"):
        IssueTemplate.from_mapping({**BASE, "assignee": "someone"})


def test_milestone_must_be_non_empty_when_present() -> None:
    assert IssueTemplate.from_mapping({**BASE, "milestone": " 6.9 "}).milestone == "6.9"
    with pytest.raises(TemplateError, match="milestone"):
        IssueTemplate.from_mapping({**BASE, "milestone": "  "})
    with pytest.raises(TemplateError, match="milestone"):
        IssueTemplate.from_mapping({**BASE, "milestone": 6.9})


def test_repo_slug() -> None:
    assert make_template().repo_slug == "acme/app"


def test_template_is_immutable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        make_template().title = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (Status.CREATED, None, True),
        (Status.EXISTS, None, True),
        (Status.MISSING, None, True),
        (Status.FAILED, "x", False),
        (Status.CREATED, "not linked", False),
    ],
)
def test_result_ok_flag(status: Status, error: str | None, expected: bool) -> None:
    result = IssueResult("t", IssueType.MAIN, "o/r", status, error=error)
    assert result.ok is expected
