# Tests

The suite covers `create_release_issues.py` (about 110 tests, under a second). It needs **no
GitHub token and no network access**: all HTTP is mocked, and the orchestration logic is tested
against an in-memory fake.

## Run the tests

From the repository root (not from inside `tests/`), with Python 3.11+:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

pytest                      # everything
pytest -v                   # one line per test
pytest tests/test_creator.py                         # one file
pytest tests/test_creator.py::test_second_run_creates_nothing   # one test
pytest -k "delete"          # tests whose name contains "delete"
pytest -x --lf              # stop at first failure / rerun only last failures
```

`pyproject.toml` already sets `pythonpath = ["."]`, so the tests import the script as
`import create_release_issues` without installing anything.

### Coverage

```bash
pytest --cov --cov-report=term-missing
pytest --cov --cov-report=html      # then open htmlcov/index.html
```

Coverage is about 99%; the only uncovered lines are the `if __name__ == "__main__"` guard and a
couple of defensive branches.

### Static checks (run in CI alongside the tests)

```bash
ruff check .
ruff format --check .
mypy create_release_issues.py
```

## What each file tests

| File | Covers |
| --- | --- |
| `test_models.py` | `IssueTemplate.from_mapping` validation (required fields, unknown fields, label parsing, milestone, issue type) and `IssueResult.ok` |
| `test_templates.py` | `load_templates` (bad YAML, missing file, exactly one main issue, duplicates), placeholder rendering, and the shipped `data/dataverse_release_issues.yaml` |
| `test_github_client.py` | `GitHubClient` request payloads, headers, pagination, error handling, write throttling, and the GraphQL `deleteIssue` call |
| `test_creator.py` | `ReleaseIssueCreator`: creating, linking, existing-issue detection, dry runs, partial failures and deletion |
| `test_cli.py` | `main()` end to end: arguments, exit codes, the `--delete` confirmation prompt, `--dry-run`, and the JSON log |
| `conftest.py` | Shared fixtures and the `FakeBackend` (see below) |

## How the tests are built

- **HTTP is mocked with [`responses`](https://github.com/getsentry/responses).** Any request
  that isn't explicitly registered fails the test, so an accidental real call can't happen.
  Tests decorate themselves with `@responses.activate`.
- **`FakeBackend` (in `conftest.py`) stands in for `GitHubClient`** when testing the creator. It
  keeps milestones, issues and sub-issue links in memory and records every call, so tests can
  assert on what was written (`backend.writes()`), what was deleted (`backend.deleted`) and in
  what order. Use `backend.seed_issue(...)` and `backend.seed_link(...)` to set up "issues that
  already exist on GitHub", and `fail_issue_titles`, `fail_link_for` or `fail_delete_for` to
  simulate API failures.
- **`make_template(**overrides)`** builds a valid `IssueTemplate`; override only the fields a
  test cares about. The `main_template` and `sub_templates` fixtures give a small release
  (one main issue in repo `pm`, sub-issues in repos `app` and `pm`).
- **CLI tests** use `tmp_path` for the YAML and log files, `monkeypatch` for `GITHUB_TOKEN` and
  `input()`, and `capsys` for output. They never write into the repository.

## Adding a test

1. Pick the file that matches the layer you're changing (see the table above).
2. For logic in `ReleaseIssueCreator`, prefer `FakeBackend`; for request/response details, use
   `responses`; for flags and exit codes, call `main([...])` as the CLI tests do.
3. Test failure paths as well as the happy path (a failed sub-issue must not stop the others,
   a failed main issue must abort, and so on).
4. Keep tests offline. If a new feature needs another GitHub endpoint, add it to `FakeBackend`
   and register it with `responses` in the client tests.

## Trying it against real GitHub

The suite never does this. To check the tool for real, use a scratch repository and a token
with access to it, then:

```bash
export GITHUB_TOKEN=...
python create_release_issues.py 0.0 my_test_template.yaml --dry-run   # reads only
python create_release_issues.py 0.0 my_test_template.yaml             # creates
python create_release_issues.py 0.0 my_test_template.yaml --delete    # cleans up (admin rights needed)
```
