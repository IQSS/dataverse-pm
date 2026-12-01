import json

import pytest
import requests
import responses

from create_release_issues import GitHubClient, GitHubError

API = "https://api.github.com"


@pytest.fixture
def client() -> GitHubClient:
    return GitHubClient("tok", write_delay=0)


def test_requires_token() -> None:
    with pytest.raises(ValueError):
        GitHubClient("")


@responses.activate
def test_sends_auth_and_api_headers(client: GitHubClient) -> None:
    responses.get(f"{API}/repos/o/r/labels", json=[])
    client.list_label_names("o", "r")
    headers = responses.calls[0].request.headers
    assert headers["Authorization"] == "Bearer tok"
    assert headers["Accept"] == "application/vnd.github+json"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"


@responses.activate
def test_pagination_follows_link_header(client: GitHubClient) -> None:
    responses.get(
        f"{API}/repos/o/r/labels",
        json=[{"name": "a"}],
        headers={"Link": f'<{API}/repos/o/r/labels?page=2>; rel="next"'},
    )
    responses.get(f"{API}/repos/o/r/labels?page=2", json=[{"name": "b"}])
    assert client.list_label_names("o", "r") == ["a", "b"]


@responses.activate
def test_find_milestone_searches_all_states_and_matches_title(client: GitHubClient) -> None:
    responses.get(
        f"{API}/repos/o/r/milestones",
        json=[{"title": "5.0", "number": 1}, {"title": "6.9", "number": 7}],
    )
    assert client.find_milestone("o", "r", "6.9") == {"title": "6.9", "number": 7}
    assert "state=all" in responses.calls[0].request.url  # type: ignore[operator]


@responses.activate
def test_find_milestone_missing_returns_none(client: GitHubClient) -> None:
    responses.get(f"{API}/repos/o/r/milestones", json=[])
    assert client.find_milestone("o", "r", "6.9") is None


@responses.activate
def test_create_milestone(client: GitHubClient) -> None:
    responses.post(f"{API}/repos/o/r/milestones", json={"number": 3, "title": "6.9"}, status=201)
    assert client.create_milestone("o", "r", "6.9")["number"] == 3
    assert json.loads(responses.calls[0].request.body) == {"title": "6.9"}  # type: ignore[arg-type]


@responses.activate
def test_create_label(client: GitHubClient) -> None:
    responses.post(f"{API}/repos/o/r/labels", json={"name": "x"}, status=201)
    client.create_label("o", "r", "x", color="ff0000")
    assert json.loads(responses.calls[0].request.body) == {"name": "x", "color": "ff0000"}  # type: ignore[arg-type]


@responses.activate
def test_create_issue_payload(client: GitHubClient) -> None:
    responses.post(f"{API}/repos/o/r/issues", json={"number": 1, "id": 2}, status=201)
    client.create_issue("o", "r", title="T", body="B", milestone_number=4, labels=["a", "b"])
    assert json.loads(responses.calls[0].request.body) == {  # type: ignore[arg-type]
        "title": "T",
        "body": "B",
        "milestone": 4,
        "labels": ["a", "b"],
    }


@responses.activate
def test_create_issue_omits_empty_optional_fields(client: GitHubClient) -> None:
    responses.post(f"{API}/repos/o/r/issues", json={"number": 1, "id": 2}, status=201)
    client.create_issue("o", "r", title="T", body="B", labels=[])
    assert json.loads(responses.calls[0].request.body) == {"title": "T", "body": "B"}  # type: ignore[arg-type]


@responses.activate
def test_add_sub_issue_uses_issue_id(client: GitHubClient) -> None:
    responses.post(f"{API}/repos/o/r/issues/5/sub_issues", json={}, status=201)
    client.add_sub_issue("o", "r", 5, 12345)
    assert json.loads(responses.calls[0].request.body) == {"sub_issue_id": 12345}  # type: ignore[arg-type]


@responses.activate
def test_http_error_includes_status_and_message(client: GitHubClient) -> None:
    responses.post(
        f"{API}/repos/o/r/issues",
        json={"message": "Validation Failed", "errors": [{"field": "title"}]},
        status=422,
    )
    with pytest.raises(GitHubError, match=r"422.*Validation Failed") as info:
        client.create_issue("o", "r", title="", body="B")
    assert info.value.status_code == 422


@responses.activate
def test_non_json_error_body(client: GitHubClient) -> None:
    responses.get(f"{API}/repos/o/r/labels", body="Bad gateway", status=502)
    with pytest.raises(GitHubError, match=r"502.*Bad gateway"):
        client.list_label_names("o", "r")


@responses.activate
def test_network_error_is_wrapped(client: GitHubClient) -> None:
    responses.get(f"{API}/repos/o/r/labels", body=requests.ConnectionError("down"))
    with pytest.raises(GitHubError, match="down"):
        client.list_label_names("o", "r")


@responses.activate
def test_write_delay_applies_to_writes_only(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("create_release_issues.time.sleep", sleeps.append)
    client = GitHubClient("tok", write_delay=0.5)
    responses.get(f"{API}/repos/o/r/labels", json=[])
    responses.post(f"{API}/repos/o/r/labels", json={}, status=201)
    client.list_label_names("o", "r")
    assert sleeps == []
    client.create_label("o", "r", "x")
    assert sleeps == [0.5]


@responses.activate
def test_list_milestone_issues_filters_by_milestone_and_drops_pull_requests(
    client: GitHubClient,
) -> None:
    responses.get(
        f"{API}/repos/o/r/issues",
        json=[
            {"title": "issue", "number": 1},
            {"title": "a pull request", "number": 2, "pull_request": {"url": "x"}},
        ],
    )
    issues = client.list_milestone_issues("o", "r", 7)
    assert [i["title"] for i in issues] == ["issue"]
    url = responses.calls[0].request.url or ""
    assert "milestone=7" in url and "state=all" in url


@responses.activate
def test_list_sub_issues(client: GitHubClient) -> None:
    responses.get(f"{API}/repos/o/r/issues/5/sub_issues", json=[{"id": 1}, {"id": 2}])
    assert [s["id"] for s in client.list_sub_issues("o", "r", 5)] == [1, 2]


@responses.activate
def test_delete_issue_sends_graphql_mutation(client: GitHubClient) -> None:
    responses.post(f"{API}/graphql", json={"data": {"deleteIssue": {"clientMutationId": None}}})
    client.delete_issue("NODE1")
    body = json.loads(responses.calls[0].request.body)  # type: ignore[arg-type]
    assert "deleteIssue" in body["query"]
    assert body["variables"] == {"id": "NODE1"}


@responses.activate
def test_delete_issue_surfaces_graphql_errors(client: GitHubClient) -> None:
    responses.post(
        f"{API}/graphql",
        json={"data": None, "errors": [{"message": "Must have admin rights to Repository."}]},
    )
    with pytest.raises(GitHubError, match="admin rights"):
        client.delete_issue("NODE1")


@responses.activate
def test_delete_issue_http_error(client: GitHubClient) -> None:
    responses.post(f"{API}/graphql", json={"message": "Bad credentials"}, status=401)
    with pytest.raises(GitHubError, match="401"):
        client.delete_issue("NODE1")
