import itertools
import json
from pathlib import Path

import pytest
import responses
from requests import PreparedRequest

import create_release_issues as cli

from .conftest import DATAVERSE_TEMPLATE

API = "https://api.github.com"

MINI = """
- issue:
    title: "Release {RELEASE NAME}: main"
    body: "main"
    labels: "Release"
    repository_owner: acme
    repository: pm
    issue_type: main_issue
- issue:
    title: "Release {RELEASE NAME}: sub"
    body: "sub"
    labels: "Release"
    repository_owner: acme
    repository: pm
    issue_type: subissue
"""


@pytest.fixture
def mini_template(tmp_path: Path) -> Path:
    path = tmp_path / "mini.yaml"
    path.write_text(MINI, encoding="utf-8")
    return path


@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")


def issue(number: int, title: str) -> dict[str, object]:
    return {
        "number": number,
        "id": 100 + number,
        "node_id": f"NODE{number}",
        "title": title,
        "html_url": f"https://github.com/acme/pm/issues/{number}",
    }


def register_repo(
    *,
    existing: list[dict[str, object]],
    new_issue_statuses: list[int] | None = None,
    milestone: str = "1.0",
) -> list[PreparedRequest]:
    """Mock a repo 'acme/pm' with the given milestone, label Release and existing issues.

    Returns a list that collects every issue-creation request.
    """
    responses.get(f"{API}/repos/acme/pm/milestones", json=[{"title": milestone, "number": 5}])
    responses.get(f"{API}/repos/acme/pm/labels", json=[{"name": "Release"}])
    responses.get(f"{API}/repos/acme/pm/issues", json=existing)
    created: list[PreparedRequest] = []
    statuses = iter(new_issue_statuses or [])
    numbers = itertools.count(len(existing) + 1)

    def create_issue(request: PreparedRequest) -> tuple[int, dict[str, str], str]:
        created.append(request)
        status = next(statuses)
        if status != 201:
            return status, {}, json.dumps({"message": "bad"})
        return 201, {}, json.dumps(issue(next(numbers), json.loads(request.body or "{}")["title"]))

    responses.add_callback(responses.POST, f"{API}/repos/acme/pm/issues", callback=create_issue)
    return created


def run(mini_template: Path, tmp_path: Path, *extra: str) -> int:
    log = tmp_path / "out.json"
    return cli.main(["1.0", str(mini_template), "--delay", "0", "--log-file", str(log), *extra])


def read_log(tmp_path: Path) -> list[dict[str, object]]:
    return json.loads((tmp_path / "out.json").read_text())  # type: ignore[no-any-return]


# ------------------------------------------------------------------- basics
def test_default_log_path_is_filesystem_safe() -> None:
    assert cli.default_log_path("6.9") == Path("release_6.9_log.json")
    assert cli.default_log_path("v 1/2") == Path("release_v_1_2_log.json")
    assert cli.default_log_path("///") == Path("release_release_log.json")
    assert cli.default_log_path("6.9", deleted=True) == Path("release_6.9_deleted_log.json")


def test_offline_dry_run_lists_issues_without_token_or_network(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    code = cli.main(["6.9", str(DATAVERSE_TEMPLATE), "--dry-run"])
    out = capsys.readouterr().out.splitlines()
    assert code == cli.EXIT_OK
    assert len(out) == 14
    assert out[0] == ("PLANNED  iqss/dataverse-pm: Release 6.9: Dataverse Release Tracking Issue")


def test_missing_template_is_a_usage_error(tmp_path: Path) -> None:
    assert cli.main(["1", str(tmp_path / "missing.yaml")]) == cli.EXIT_USAGE


@pytest.mark.parametrize("extra", [[], ["--delete"], ["--delete", "--dry-run"]])
def test_missing_token_is_a_usage_error(
    mini_template: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert cli.main(["1.0", str(mini_template), *extra]) == cli.EXIT_USAGE


# ----------------------------------------------------------------- milestone arg
@responses.activate
@pytest.mark.usefixtures("token")
def test_milestone_defaults_to_the_release_name(mini_template: Path, tmp_path: Path) -> None:
    created = register_repo(existing=[], new_issue_statuses=[201, 201], milestone="1.0")
    responses.post(f"{API}/repos/acme/pm/issues/1/sub_issues", json={}, status=201)

    assert run(mini_template, tmp_path) == cli.EXIT_OK

    assert json.loads(created[0].body or "{}")["milestone"] == 5  # found "1.0", the name


@responses.activate
@pytest.mark.usefixtures("token")
def test_milestone_option_overrides_the_default(mini_template: Path, tmp_path: Path) -> None:
    created = register_repo(existing=[], new_issue_statuses=[201, 201], milestone="Sprint 3")
    responses.post(f"{API}/repos/acme/pm/issues/1/sub_issues", json={}, status=201)

    assert run(mini_template, tmp_path, "--milestone", "Sprint 3") == cli.EXIT_OK

    payload = json.loads(created[0].body or "{}")
    assert payload["milestone"] == 5  # the "Sprint 3" milestone
    assert payload["title"] == "Release 1.0: main"  # titles still use the release name
    assert not [
        c
        for c in responses.calls
        if c.request.method == "POST" and "milestones" in (c.request.url or "")
    ]


@responses.activate
@pytest.mark.usefixtures("token")
def test_milestone_option_is_used_to_find_existing_issues(
    mini_template: Path, tmp_path: Path
) -> None:
    created = register_repo(
        existing=[issue(1, "Release 1.0: main"), issue(2, "Release 1.0: sub")],
        milestone="Sprint 3",
    )
    responses.get(f"{API}/repos/acme/pm/issues/1/sub_issues", json=[{"id": 102}])

    assert run(mini_template, tmp_path, "--milestone", "Sprint 3") == cli.EXIT_OK
    assert created == []  # both found in the "Sprint 3" milestone


def test_milestone_placeholder_follows_the_milestone_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    template = tmp_path / "t.yaml"
    template.write_text(MINI.replace('body: "main"', 'body: "ms={MILESTONE}"'), encoding="utf-8")
    captured: dict[str, str] = {}
    real_render_all = cli.render_all

    def spy(
        templates: list[cli.IssueTemplate], name: str, milestone: str
    ) -> list[cli.IssueTemplate]:
        rendered = real_render_all(templates, name, milestone)
        captured["body"] = rendered[0].body
        return rendered

    monkeypatch.setattr(cli, "render_all", spy)
    cli.main(["6.9", str(template), "--dry-run"])
    assert captured["body"] == "ms=6.9"
    cli.main(["6.9", str(template), "--milestone", "6.9 Sprint 2", "--dry-run"])
    assert captured["body"] == "ms=6.9 Sprint 2"


def test_old_three_positional_form_is_rejected(
    mini_template: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["6.9", "6.9", str(mini_template)])
    assert info.value.code == cli.EXIT_USAGE
    assert "unrecognized arguments" in capsys.readouterr().err


# ------------------------------------------------------------------- create
@responses.activate
@pytest.mark.usefixtures("token")
def test_create_end_to_end(
    mini_template: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    created = register_repo(existing=[], new_issue_statuses=[201, 201])
    responses.post(f"{API}/repos/acme/pm/issues/1/sub_issues", json={}, status=201)

    assert run(mini_template, tmp_path) == cli.EXIT_OK

    assert len(created) == 2
    saved = read_log(tmp_path)
    assert [r["title"] for r in saved] == ["Release 1.0: main", "Release 1.0: sub"]
    assert [r["status"] for r in saved] == ["created", "created"]
    assert saved[1]["linked_to_parent"] is True
    assert "CREATED" in capsys.readouterr().out


@responses.activate
@pytest.mark.usefixtures("token")
def test_existing_issues_are_skipped(
    mini_template: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    created = register_repo(existing=[issue(1, "Release 1.0: main"), issue(2, "Release 1.0: sub")])
    responses.get(f"{API}/repos/acme/pm/issues/1/sub_issues", json=[{"id": 102}])

    assert run(mini_template, tmp_path) == cli.EXIT_OK

    assert created == []
    assert [r["status"] for r in read_log(tmp_path)] == ["exists", "exists"]
    assert "EXISTS" in capsys.readouterr().out


@responses.activate
@pytest.mark.usefixtures("token")
def test_subissue_failure_returns_nonzero_but_still_writes_log(
    mini_template: Path, tmp_path: Path
) -> None:
    register_repo(existing=[], new_issue_statuses=[201, 422])
    responses.post(f"{API}/repos/acme/pm/issues/1/sub_issues", json={}, status=201)

    assert run(mini_template, tmp_path) == cli.EXIT_FAILURE

    saved = read_log(tmp_path)
    assert saved[0]["error"] is None
    assert saved[1]["status"] == "failed"


@responses.activate
@pytest.mark.usefixtures("token")
def test_main_issue_failure_returns_nonzero_and_writes_no_log(
    mini_template: Path, tmp_path: Path
) -> None:
    register_repo(existing=[], new_issue_statuses=[422])
    assert run(mini_template, tmp_path) == cli.EXIT_FAILURE
    assert not (tmp_path / "out.json").exists()


@responses.activate
@pytest.mark.usefixtures("token")
def test_online_dry_run_checks_existing_and_writes_nothing(
    mini_template: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])
    responses.get(f"{API}/repos/acme/pm/issues/1/sub_issues", json=[])

    assert run(mini_template, tmp_path, "--dry-run") == cli.EXIT_OK

    out = capsys.readouterr().out
    assert "EXISTS" in out and "PLANNED" in out
    assert [c.request.method for c in responses.calls if c.request.method != "GET"] == []
    assert not (tmp_path / "out.json").exists()


# ------------------------------------------------------------------- delete
def graphql_ok() -> None:
    responses.post(f"{API}/graphql", json={"data": {"deleteIssue": {"clientMutationId": None}}})


def graphql_bodies() -> list[dict[str, object]]:
    return [
        json.loads(c.request.body or "{}")
        for c in responses.calls
        if c.request.url == f"{API}/graphql"
    ]


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_with_yes_flag(mini_template: Path, tmp_path: Path) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main"), issue(2, "Release 1.0: sub")])
    graphql_ok()

    assert run(mini_template, tmp_path, "--delete", "--yes") == cli.EXIT_OK

    deleted = [b["variables"] for b in graphql_bodies()]
    assert deleted == [{"id": "NODE2"}, {"id": "NODE1"}]  # sub-issue first
    saved = read_log(tmp_path)
    assert [r["status"] for r in saved] == ["deleted", "deleted"]


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_prompts_and_proceeds_when_release_name_typed(
    mini_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])
    graphql_ok()
    monkeypatch.setattr("builtins.input", lambda _prompt: "1.0")

    assert run(mini_template, tmp_path, "--delete") == cli.EXIT_OK
    assert len(graphql_bodies()) == 1


@responses.activate
@pytest.mark.usefixtures("token")
@pytest.mark.parametrize("answer", ["", "no", "yes", "2.0"])
def test_delete_aborts_on_wrong_confirmation(
    mini_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)

    assert run(mini_template, tmp_path, "--delete") == cli.EXIT_ABORTED
    assert graphql_bodies() == []


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_aborts_when_input_is_not_available(
    mini_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])

    def no_input(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert run(mini_template, tmp_path, "--delete") == cli.EXIT_ABORTED
    assert graphql_bodies() == []


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_dry_run_never_prompts_or_deletes(
    mini_template: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])

    assert run(mini_template, tmp_path, "--delete", "--dry-run") == cli.EXIT_OK

    assert graphql_bodies() == []
    assert "PLANNED" in capsys.readouterr().out


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_with_nothing_to_delete(
    mini_template: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    register_repo(existing=[])
    assert run(mini_template, tmp_path, "--delete", "--yes") == cli.EXIT_OK
    assert "Nothing to delete" in capsys.readouterr().out


@responses.activate
@pytest.mark.usefixtures("token")
def test_delete_failure_returns_nonzero(mini_template: Path, tmp_path: Path) -> None:
    register_repo(existing=[issue(1, "Release 1.0: main")])
    responses.post(f"{API}/graphql", json={"errors": [{"message": "Must have admin rights"}]})

    assert run(mini_template, tmp_path, "--delete", "--yes") == cli.EXIT_FAILURE
    assert read_log(tmp_path)[0]["status"] == "failed"
