import pytest

from create_release_issues import (
    IssueTemplate,
    IssueType,
    ReleaseIssueCreator,
    ReleaseIssueError,
    Status,
    plan_issues,
)

from .conftest import FakeBackend, make_template


def all_templates(main: IssueTemplate, subs: list[IssueTemplate]) -> list[IssueTemplate]:
    return [*subs, main]  # deliberately main-last: the creator must not depend on order


# --------------------------------------------------------------------- creation
def test_creates_main_then_subissues_and_links_them(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    results = ReleaseIssueCreator(backend).create_all(all_templates(main_template, sub_templates))

    assert [r.title for r in results] == [
        "Release 1.0: tracking",
        "Release 1.0: a",
        "Release 1.0: b",
    ]
    assert all(r.ok and r.status is Status.CREATED for r in results)
    assert results[0].issue_type is IssueType.MAIN
    assert not results[0].linked_to_parent
    assert all(r.linked_to_parent for r in results[1:])

    created = [args[2] for name, args in backend.calls if name == "create_issue"]
    assert created[0] == "Release 1.0: tracking"  # main issue is created first

    links = [args for name, args in backend.calls if name == "add_sub_issue"]
    # parent is the main issue (repo "pm", number 1); sub-issue ids are the REST ids
    assert links == [("acme", "pm", 1, 9001), ("acme", "pm", 1, 9002)]


def test_results_carry_github_identifiers(main_template: IssueTemplate) -> None:
    results = ReleaseIssueCreator(FakeBackend()).create_all([main_template])
    assert results[0].number == 1
    assert results[0].issue_id == 9000
    assert results[0].node_id == "NODE1"
    assert results[0].url == "https://github.com/acme/pm/issues/1"


def test_missing_milestone_and_labels_are_created_once_per_repo(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    milestones = [a for n, a in backend.calls if n == "create_milestone"]
    assert milestones == [("acme", "pm", "1.0"), ("acme", "app", "1.0")]

    labels = [a for n, a in backend.calls if n == "create_label"]
    assert ("acme", "pm", "Release") in labels
    assert ("acme", "pm", "Size: 3") in labels
    assert len(labels) == len(set(labels)) == 4  # Release + Size: 3 in pm and in app


def test_existing_milestone_and_labels_are_reused(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(
        milestones={("pm", "1.0"): 11, ("app", "1.0"): 12},
        labels={("acme", "pm"): ["release", "SIZE: 3"], ("acme", "app"): ["Release", "Size: 3"]},
    )
    ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    assert "create_milestone" not in backend.names()
    assert "create_label" not in backend.names()  # label match is case-insensitive
    issue_calls = [a for n, a in backend.calls if n == "create_issue"]
    assert issue_calls[0][3] == 11  # milestone number passed through
    assert issue_calls[1][3] == 12


def test_repository_resources_are_prepared_before_any_issue_is_created(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])
    names = backend.names()
    last_setup = max(i for i, n in enumerate(names) if n in {"create_label", "create_milestone"})
    assert last_setup < names.index("create_issue")


def test_main_issue_failure_aborts(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(fail_issue_titles={main_template.title})
    with pytest.raises(ReleaseIssueError, match="main issue"):
        ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])
    assert backend.names().count("create_issue") == 1  # nothing else attempted


def test_subissue_creation_failure_is_recorded_and_others_continue(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(fail_issue_titles={"Release 1.0: a"})
    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    assert [r.ok for r in results] == [True, False, True]
    assert results[1].status is Status.FAILED
    assert results[1].number is None
    assert "boom" in (results[1].error or "")
    assert results[2].linked_to_parent


def test_link_failure_keeps_issue_info_and_flags_error(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(fail_link_for={9001})
    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    failed = results[1]
    assert not failed.ok and not failed.linked_to_parent
    assert failed.status is Status.CREATED
    assert failed.url and failed.number  # the issue exists; the user can link it by hand
    assert "not linked" in (failed.error or "")
    assert results[2].ok


def test_requires_exactly_one_main_issue(sub_templates: list[IssueTemplate]) -> None:
    for action in (
        ReleaseIssueCreator(FakeBackend()).create_all,
        ReleaseIssueCreator(FakeBackend()).delete_all,
        plan_issues,
    ):
        with pytest.raises(ReleaseIssueError, match="Exactly one main_issue"):
            action(sub_templates)


def test_repository_matching_ignores_case() -> None:
    backend = FakeBackend()
    main = make_template(issue_type="main_issue", repository="PM", title="m")
    sub = make_template(repository="pm", repository_owner="ACME", title="s")
    ReleaseIssueCreator(backend).create_all([main, sub])
    assert backend.names().count("find_milestone") == 1  # looked up once, cached


# -------------------------------------------------------------- existing issues
def test_existing_issues_are_detected_and_not_recreated(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(labels={("acme", "pm"): ["Release", "Size: 3"]})
    main = backend.seed_issue("pm", main_template.title)
    sub_a = backend.seed_issue("app", "Release 1.0: a")
    backend.seed_link("pm", main["number"], sub_a["id"])
    backend.seed_issue("pm", "Release 1.0: b")  # exists but is not yet linked

    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    assert [r.status for r in results] == [Status.EXISTS] * 3
    assert all(r.ok for r in results)
    assert results[0].number == main["number"]
    assert "create_issue" not in backend.names()
    assert "create_milestone" not in backend.names()
    # the unlinked sub-issue is attached; the already-linked one is left alone
    assert [r.linked_to_parent for r in results[1:]] == [True, True]
    assert backend.names().count("add_sub_issue") == 1


def test_only_missing_issues_are_created_and_resources_prepared_for_them_only(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(labels={("acme", "pm"): ["Release", "Size: 3"]})
    main = backend.seed_issue("pm", main_template.title)
    backend.seed_link("pm", main["number"], backend.seed_issue("app", "Release 1.0: a")["id"])
    # "Release 1.0: b" (repo pm) does not exist yet

    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    assert [r.status for r in results] == [Status.EXISTS, Status.EXISTS, Status.CREATED]
    created = [a for n, a in backend.calls if n == "create_issue"]
    assert [c[2] for c in created] == ["Release 1.0: b"]
    assert backend.names().count("create_milestone") == 0  # 'pm' milestone already existed
    links = [a for n, a in backend.calls if n == "add_sub_issue"]
    assert links == [("acme", "pm", main["number"], results[2].issue_id)]


def test_title_must_match_exactly_and_milestone_scopes_the_search(
    main_template: IssueTemplate,
) -> None:
    backend = FakeBackend()
    backend.seed_issue("pm", main_template.title + " (copy)")  # different title
    backend.seed_issue("pm", main_template.title, milestone="0.9")  # different release
    results = ReleaseIssueCreator(backend).create_all([main_template])
    assert results[0].status is Status.CREATED


def test_existing_issue_link_failure_is_reported(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend(labels={("acme", "pm"): ["Release", "Size: 3"]})
    backend.seed_issue("pm", main_template.title)
    unlinked = backend.seed_issue("app", "Release 1.0: a")
    backend.seed_issue("pm", "Release 1.0: b")
    backend.fail_link_for = {unlinked["id"]}

    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates])

    assert results[1].status is Status.EXISTS
    assert not results[1].ok
    assert "Exists but not linked" in (results[1].error or "")


def test_second_run_creates_nothing(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    templates = [main_template, *sub_templates]
    ReleaseIssueCreator(backend).create_all(templates)
    writes_after_first = len(backend.writes())

    results = ReleaseIssueCreator(backend).create_all(templates)  # fresh instance, same GitHub

    assert [r.status for r in results] == [Status.EXISTS] * 3
    assert len(backend.writes()) == writes_after_first
    assert all(r.linked_to_parent for r in results[1:])


# --------------------------------------------------------------------- dry run
def test_dry_run_reports_existing_and_planned_without_writing(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    backend.seed_issue("pm", main_template.title)

    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates], dry_run=True)

    assert [r.status for r in results] == [Status.EXISTS, Status.PLANNED, Status.PLANNED]
    assert backend.writes() == []


def test_dry_run_with_nothing_existing(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    results = ReleaseIssueCreator(backend).create_all([main_template, *sub_templates], dry_run=True)
    assert [r.status for r in results] == [Status.PLANNED] * 3
    assert backend.writes() == []


def test_plan_issues_performs_no_io(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    plan = plan_issues([*sub_templates, main_template])
    assert [p.issue_type for p in plan] == [IssueType.MAIN, IssueType.SUBISSUE, IssueType.SUBISSUE]
    assert all(p.status is Status.PLANNED and p.number is None for p in plan)


# -------------------------------------------------------------------- deletion
def seeded_release(
    backend: FakeBackend, main: IssueTemplate, subs: list[IssueTemplate]
) -> list[dict[str, object]]:
    return [backend.seed_issue(t.repository, t.title) for t in (main, *subs)]


def test_delete_removes_subissues_before_main(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    main, a, b = seeded_release(backend, main_template, sub_templates)

    results = ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates])

    assert [r.status for r in results] == [Status.DELETED] * 3  # reported main first
    assert backend.deleted == [a["node_id"], b["node_id"], main["node_id"]]
    assert all(r.ok for r in results)


def test_delete_leaves_other_issues_alone(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    seeded_release(backend, main_template, sub_templates)
    backend.seed_issue("pm", "Unrelated issue in the same milestone")
    backend.seed_issue("pm", main_template.title, milestone="0.9")  # previous release

    ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates])

    remaining = {(i["title"], i["milestone_number"]) for i in backend.issues}
    assert len(remaining) == 2
    assert ("Unrelated issue in the same milestone", backend.milestones[("pm", "1.0")]) in remaining


def test_delete_reports_missing_issues_as_ok(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    backend.seed_issue("pm", main_template.title)

    results = ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates])

    assert [r.status for r in results] == [Status.DELETED, Status.MISSING, Status.MISSING]
    assert all(r.ok for r in results)


def test_delete_when_milestone_does_not_exist(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    results = ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates])
    assert [r.status for r in results] == [Status.MISSING] * 3
    assert backend.writes() == []


def test_delete_dry_run_deletes_nothing(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    seeded_release(backend, main_template, sub_templates)
    results = ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates], dry_run=True)
    assert [r.status for r in results] == [Status.PLANNED] * 3
    assert backend.deleted == []


def test_delete_failure_is_recorded_and_others_continue(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    _, a, _ = seeded_release(backend, main_template, sub_templates)
    backend.fail_delete_for = {str(a["node_id"])}

    results = ReleaseIssueCreator(backend).delete_all([main_template, *sub_templates])

    assert [r.status for r in results] == [Status.DELETED, Status.FAILED, Status.DELETED]
    assert "forbidden" in (results[1].error or "")
    assert not results[1].ok


def test_delete_after_dry_run_uses_the_same_snapshot(
    main_template: IssueTemplate, sub_templates: list[IssueTemplate]
) -> None:
    backend = FakeBackend()
    seeded_release(backend, main_template, sub_templates)
    creator = ReleaseIssueCreator(backend)
    templates = [main_template, *sub_templates]

    creator.delete_all(templates, dry_run=True)
    creator.delete_all(templates)

    assert backend.names().count("list_milestone_issues") == 2  # one per repo, not per call
