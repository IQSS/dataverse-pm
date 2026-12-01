# release-issues

Create a GitHub **release tracking issue** and its **sub-issues** from a YAML template.
Each sub-issue is created in its own repository (for example `dataverse`, `dataverse-pm`,
`dataverse.harvard.edu`), labelled, assigned to the release milestone, and attached to the
main issue as a GitHub sub-issue.

This is a standalone rewrite of `scripts/create_release_issues.py` from
[IQSS/dvpm](https://github.com/IQSS/dvpm). It is a **single file**, `create_release_issues.py`, with
no local modules: copy it anywhere and run it. It talks to the GitHub API directly, so its only
dependencies are `requests` and `pyyaml`.

## Install

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt        # runtime only
pip install -r requirements-dev.txt    # plus pytest, ruff, mypy, responses
```

## Usage

```bash
export GITHUB_TOKEN=...     # see "Token permissions" below

# 1. Preview. Without a token this only lists the template; with a token it also
#    checks GitHub for issues that already exist. Nothing is ever written.
python create_release_issues.py 6.9 data/dataverse_release_issues.yaml --dry-run

# 2. Create the issues that don't exist yet.
python create_release_issues.py 6.9 data/dataverse_release_issues.yaml

# 3. Delete the release's issues (asks you to type the release name first).
python create_release_issues.py 6.9 data/dataverse_release_issues.yaml --delete
```

| Argument / option | Meaning |
| --- | --- |
| `name` | Release name; replaces `{RELEASE NAME}` in titles and bodies (e.g. `6.9`) |
| `template` | Path to the YAML template |
| `--milestone TITLE` | Milestone title; replaces `{MILESTONE}`, is assigned to every issue and is created in each repository if missing. **Defaults to the release name**, so it is only needed when they differ (e.g. `--milestone "6.9 Sprint 3"`) |
| `--delete` | **Permanently delete** the release's existing issues instead of creating them |
| `--yes` | Skip the confirmation prompt for `--delete` |
| `--dry-run` | Report what would happen without writing anything (works with `--delete` too) |
| `--log-file PATH` | JSON results file (default `release_<name>_log.json`, or `..._deleted_log.json`) |
| `--delay SECONDS` | Pause after each GitHub write (default `1.0`) to avoid secondary rate limits |
| `-v`, `--verbose` | Debug logging |

The release name and milestone used to be two positional arguments (`6.9 6.9 template.yaml`).
That form is now rejected with an "unrecognized arguments" error; drop the second value.

Every issue is reported with a status: `PLANNED`, `CREATED`, `EXISTS`, `DELETED`, `MISSING`
(nothing to delete) or `FAILED`.

**Exit codes:** `0` success, `1` a GitHub operation failed, `2` bad template / missing token /
usage error, `3` you declined the deletion prompt.

### Existing issues

An issue **exists** when an issue (pull requests are ignored) with *exactly* the rendered title is
in the release milestone (`--milestone`, or the release name) of the template's repository. So the
check is scoped to the release:
the same title in another milestone does not count, and renaming an issue or moving it to a
different milestone makes the tool treat it as missing.

When you run the tool again (for example after a partial failure):

- existing issues are left untouched, never duplicated;
- existing sub-issues that are not attached to the main issue yet are attached to it;
- only the missing issues are created, and milestones/labels are only created where needed.

### Deleting

`--delete` removes only issues that match a template title in the release milestone, sub-issues
first and the main issue last. It lists them and asks you to type the release name before
deleting anything; use `--yes` for non-interactive runs, or `--dry-run` to just see the list.

Deletion is **permanent** and uses GitHub's GraphQL `deleteIssue` mutation (the REST API cannot
delete issues). GitHub requires **admin** rights on the repository for this; a repository where
it is refused is reported as `FAILED` and the rest continue. Milestones and labels are never
deleted.

The JSON log records, for every template, the status, issue number, REST id, node id, URL,
whether it was linked to the main issue, and any error. If a sub-issue was created but could not
be linked, its URL is still logged so you can attach it by hand.

### Token permissions

A fine-grained personal access token with **Issues: read and write** (this also covers labels and
milestones) on every repository named in the template, or a classic token with `repo` scope.
Sub-issues must belong to the same owner as the main issue. `--delete` additionally needs admin
rights on those repositories.

## Template format

A YAML list of `issue:` entries; exactly one must have `issue_type: main_issue`.

```yaml
- issue:
    title: "Release {RELEASE NAME}: Tracking Issue"
    body: |
      ## Overview
      ...
    labels: "Release, Size: 50"        # comma-separated string or YAML list
    repository_owner: iqss
    repository: dataverse-pm
    issue_type: main_issue             # or: subissue
```

Unknown keys, blank required fields, an unknown `issue_type`, or anything other than exactly one
main issue cause the run to stop *before* anything is created. See
[`data/dataverse_release_issues.yaml`](data/dataverse_release_issues.yaml) for the full
Dataverse release template.

## Behaviour notes

- Milestones and labels are checked for the repositories that need new issues; missing ones are
  created (labels with a neutral colour). Label matching is case-insensitive.
- The main issue is handled first. If creating it fails, nothing else is attempted.
- A failing sub-issue is recorded and the rest continue.
- Templates are validated up front (required fields, known fields, exactly one main issue, no
  duplicate repository + title); any problem stops the run before GitHub is touched.

## Development

```bash
pytest --cov            # tests mock all HTTP; no token or network needed
ruff check . && ruff format --check .
mypy create_release_issues.py
```

```bash
create_release_issues.py   the whole tool: models, template loading, GitHub client,
                           orchestration and CLI, in that order
data/                      the Dataverse release template
tests/                     unit tests plus CLI end-to-end tests against mocked HTTP
```

## Differences from the original dvpm script

- REST API instead of GraphQL for creating (milestone creation was already REST-only), removing
  the `gql`, `aiohttp` and `polars` dependencies; GraphQL is used only for deletion.
- Plain dataclasses instead of pydantic models, and one file instead of a package.
- Detects existing issues and deletes releases (`--delete`).
- Fixed a malformed markdown link in the "Announce release" issue of the Dataverse template.
- Fixes: label creation was done by calling the add-labels mutation; the milestone creation
  check compared the status to `'200'`; a missing milestone raised `IndexError`; logging was
  configured twice; labels were split only on `", "`.
- Invalid templates are an error instead of a warning-and-skip, so a release checklist cannot
  silently lose an item.
- Added `--dry-run`, `--log-file`, `--delay`, exit codes, and an automated test suite.
