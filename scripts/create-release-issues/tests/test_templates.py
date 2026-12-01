import re
from pathlib import Path

import pytest

from create_release_issues import IssueType, TemplateError, load_templates, render, render_all

from .conftest import DATAVERSE_TEMPLATE, make_template

VALID = """
- issue:
    title: "Release {RELEASE NAME}: main"
    body: "Body for {RELEASE NAME} / {MILESTONE}"
    labels: "Release"
    repository_owner: acme
    repository: pm
    issue_type: main_issue
    milestone: '{MILESTONE}'
- issue:
    title: "Release {RELEASE NAME}: sub"
    body: "sub"
    repository_owner: acme
    repository: app
    issue_type: subissue
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "t.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_valid_template(tmp_path: Path) -> None:
    templates = load_templates(write(tmp_path, VALID))
    assert [t.issue_type for t in templates] == [IssueType.MAIN, IssueType.SUBISSUE]


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="Cannot read"):
        load_templates(tmp_path / "nope.yaml")


def test_invalid_yaml(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="Invalid YAML"):
        load_templates(write(tmp_path, "- issue: [unclosed"))


@pytest.mark.parametrize("text", ["", "{}", "key: value", "[]"])
def test_not_a_non_empty_list(tmp_path: Path, text: str) -> None:
    with pytest.raises(TemplateError, match="non-empty YAML list"):
        load_templates(write(tmp_path, text))


def test_entry_without_issue_key(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="Entry 1"):
        load_templates(write(tmp_path, "- title: x"))


def test_invalid_entry_is_an_error_not_skipped(tmp_path: Path) -> None:
    text = VALID + "- issue:\n    title: bad\n"
    with pytest.raises(TemplateError, match="Entry 3"):
        load_templates(write(tmp_path, text))


def test_requires_exactly_one_main_issue(tmp_path: Path) -> None:
    only_sub = VALID.split("- issue:")[2]
    with pytest.raises(TemplateError, match="exactly one main_issue"):
        load_templates(write(tmp_path, "- issue:" + only_sub))
    with pytest.raises(TemplateError, match="exactly one main_issue"):
        load_templates(write(tmp_path, VALID + VALID))


def test_render_replaces_placeholders_and_sets_milestone() -> None:
    template = make_template(title="Release {RELEASE NAME}", body="{RELEASE NAME} {MILESTONE}")
    rendered = render(template, "6.9", "6.9 sprint")
    assert rendered.title == "Release 6.9"
    assert rendered.body == "6.9 6.9 sprint"
    assert rendered.milestone == "6.9 sprint"
    assert template.title == "Release {RELEASE NAME}"  # original untouched


def test_render_all_puts_main_first(tmp_path: Path) -> None:
    templates = load_templates(write(tmp_path, VALID))
    rendered = render_all(list(reversed(templates)), "2.0", "2.0")
    assert rendered[0].issue_type is IssueType.MAIN
    assert rendered[0].title == "Release 2.0: main"


def test_shipped_dataverse_template_is_valid() -> None:
    templates = render_all(load_templates(DATAVERSE_TEMPLATE), "6.9", "6.9")
    assert len(templates) == 14  # 1 main issue + 13 sub-issues
    assert templates[0].issue_type is IssueType.MAIN
    assert templates[0].labels == ("Release", "Dataverse Project", "Harvard Dataverse", "Size: 50")
    assert all("{RELEASE NAME}" not in t.title + t.body for t in templates)
    assert all("{MILESTONE}" not in t.title + t.body for t in templates)
    assert {t.repository for t in templates} == {
        "dataverse-pm",
        "dataverse",
        "dataverse.harvard.edu",
    }


def test_duplicate_repo_and_title_rejected(tmp_path: Path) -> None:
    dup = VALID + "- issue:" + VALID.split("- issue:")[2]
    with pytest.raises(TemplateError, match="Duplicate issue"):
        load_templates(write(tmp_path, dup))


def test_same_title_in_different_repos_is_allowed(tmp_path: Path) -> None:
    other_repo = VALID.split("- issue:")[2].replace("repository: app", "repository: other")
    other_repo = other_repo.replace("{RELEASE NAME}: sub", "{RELEASE NAME}: main")
    assert len(load_templates(write(tmp_path, VALID + "- issue:" + other_repo))) == 3


def test_shipped_template_has_no_malformed_markdown_links() -> None:
    text = DATAVERSE_TEMPLATE.read_text(encoding="utf-8")
    assert not re.search(r"\]\s+\(", text), "space between ] and ( breaks a markdown link"
    mailing_list = "[Announce the Release on the Mailing List](https://groups.google.com/g/dataverse-community)"
    assert mailing_list in text
