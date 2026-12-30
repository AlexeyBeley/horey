# horey.github_ui

A small local web server, run in a docker container on the developer's machine, that watches GitHub
Actions workflow runs and shows them on one status page.

You give it a list of **monitored items** (repository + workflow file + optional filters) and a
**since** time. A background refresher polls GitHub and keeps everything in memory. The page and the
JSON API are always answered from memory, so requests take milliseconds and never call GitHub.

An AI session (or you, with curl) controls the list over HTTP and reads a compact JSON summary.
Nothing is persisted: every container starts with an empty list.

## Configuration

All configuration comes from environment variables. There are no configuration files.

| Variable | Default | Notes |
|---|---|---|
| `GITHUB_UI_GITHUB_OWNER` | required | GitHub organisation. |
| `GITHUB_UI_GITHUB_PAT` | required | Read-only token (Actions: read). |
| `GITHUB_UI_CONTROL_TOKEN` | required | Shared secret for mutating requests, at least 16 characters. |
| `GITHUB_UI_HOST` | `0.0.0.0` | Bind address inside the container. |
| `GITHUB_UI_PORT` | `8080` | |
| `GITHUB_UI_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma separated Host header names (port ignored). |
| `GITHUB_UI_REFRESH_INTERVAL_SECONDS` | `10` | Minimum 5. |
| `GITHUB_UI_GITHUB_TIMEOUT_SECONDS` | `5` | Per GitHub request. |
| `GITHUB_UI_MAX_PARALLEL_REQUESTS` | `8` | |
| `GITHUB_UI_PAGE_POLL_SECONDS` | `5` | How often the page polls the server. |
| `GITHUB_UI_MAX_ITEMS` | `200` | |

If a required variable is missing or a value is invalid, the server logs which variable is wrong
(never its value) and exits with code 2. The tokens never appear in logs, responses or `repr()`.

## Running

```bash
cd github_ui
make build                 # docker build -f github_ui/docker/Dockerfile -t horey-github-ui .
export GITHUB_UI_GITHUB_OWNER=org-horey
export GITHUB_UI_GITHUB_PAT=...           # read-only token
export GITHUB_UI_CONTROL_TOKEN=$(openssl rand -hex 24)
make run                   # GITHUB_UI_HOST_PORT=8080 by default
open http://127.0.0.1:8080/
make logs
make stop
```

`make run` fails if one of the three required variables is not set. It passes them to docker by
name (`-e NAME`), so their values never show up in the process list or in make's output, and it
publishes the port on `127.0.0.1` only.

The optional settings (`GITHUB_UI_REFRESH_INTERVAL_SECONDS`, `GITHUB_UI_ALLOWED_HOSTS`,
`GITHUB_UI_GITHUB_TIMEOUT_SECONDS`, `GITHUB_UI_MAX_PARALLEL_REQUESTS`, `GITHUB_UI_PAGE_POLL_SECONDS`,
`GITHUB_UI_MAX_ITEMS`) are passed to the container the same way when they are set in your environment;
otherwise the defaults apply. `GITHUB_UI_HOST` and `GITHUB_UI_PORT` are not passed: inside the
container the server always listens on `0.0.0.0:8080`. Change the host side with `GITHUB_UI_HOST_PORT`.

## HTTP API

Mutating requests (POST, PATCH, PUT, DELETE) need the `X-GitHub-UI-Token` header and a JSON body
(`Content-Type: application/json`, at most 256 KB).

| Method | Path | Description |
|---|---|---|
| GET | `/health-check` | `ok`. No auth, no Host check. |
| GET | `/` | Status page. |
| GET | `/api/fragment` | HTML fragment of the page. `ETag` / `If-None-Match` -> 304. |
| GET | `/api/state` | Full JSON state. `ETag` / `If-None-Match` -> 304. |
| GET | `/api/summary` | Compact JSON for an AI session: overall, counts, problems, stale items. |
| GET | `/api/items` | Monitored items in insertion order. |
| POST | `/api/items` | Add one item or `{"items": [...]}`. All or nothing (422). Over `max_items` -> 409. |
| PATCH | `/api/items/{item_id}` | `{description?, since?}`; `since: null` clears the per item override. 404 if missing. |
| DELETE | `/api/items/{item_id}` | `{"removed": true\|false}`. Idempotent. |
| DELETE | `/api/items` | `{"removed": N}`. |
| PUT | `/api/since` | `{"since": "<ISO 8601>"}` sets the global since. |
| POST | `/api/refresh` | Schedule an immediate refresh. 202. |

Item fields: `repo`, `workflow_file` (e.g. `build.yml`), `description` (1-200 chars, shown in the
first column), optional `branch`, `event`, `title_contains` (case-sensitive substring of the run's
display title, so several items can share one repository and workflow) and `since`. Times are
ISO 8601; naive values are UTC. The `item_id` is derived from repo, workflow_file, branch, event and
title_contains, so adding the same item twice returns the same id with `"created": false`.

Errors are `{"error": "<code>", "detail": "<text>"}` with the codes `invalid_input`, `not_found`,
`too_many_items`, `unauthorized`, `forbidden_host`, `method_not_allowed`,
`unsupported_media_type`, `payload_too_large`.

Examples:

```bash
curl -sS -X POST http://127.0.0.1:8080/api/items \
  -H "Content-Type: application/json" -H "X-GitHub-UI-Token: $GITHUB_UI_CONTROL_TOKEN" \
  -d '{"items":[{"repo":"repo-horey","workflow_file":"build.yml","branch":"main",
                 "event":"workflow_dispatch","title_contains":"component_horey",
                 "description":"component_horey"}]}'
curl -sS -X PUT http://127.0.0.1:8080/api/since -H "Content-Type: application/json" \
  -H "X-GitHub-UI-Token: $GITHUB_UI_CONTROL_TOKEN" -d '{"since":"2026-01-01T00:00:00Z"}'
curl -sS -X PATCH http://127.0.0.1:8080/api/items/<item_id> -H "Content-Type: application/json" \
  -H "X-GitHub-UI-Token: $GITHUB_UI_CONTROL_TOKEN" -d '{"since":null}'
curl -sS -X DELETE http://127.0.0.1:8080/api/items/<item_id> \
  -H "X-GitHub-UI-Token: $GITHUB_UI_CONTROL_TOKEN"
curl -sS http://127.0.0.1:8080/api/summary
```

## Security model

- **Loopback only.** `make run` publishes the container port on `127.0.0.1`, never on all interfaces.
- **Host check.** Every endpoint except `/health-check` requires a Host header whose name is in
  `GITHUB_UI_ALLOWED_HOSTS` (403 otherwise). This blocks DNS rebinding attacks from web pages.
- **Token.** POST, PATCH, PUT and DELETE require `X-GitHub-UI-Token` equal to
  `GITHUB_UI_CONTROL_TOKEN` (constant time comparison, 401 otherwise). GET never changes state.
- **No CORS.** No `Access-Control-*` headers are ever sent, so a browser blocks cross-origin requests
  that carry the custom token header at the preflight.
- The page itself is read only: it never sends mutating requests and never sees the control token.
  It loads no external resources, and every value it shows is HTML-escaped on the server. Only
  `https://github.com/` run URLs become links.

## How runs are selected

For each item, the candidate runs are the runs of its workflow that:

- were created at or after the effective since (the item's `since` if set, else the global since;
  the global default is server start minus one hour),
- match `branch` and `event` when set,
- contain `title_contains` in their display title when set (runs without a display title never
  match a title filter).

The selected run is the candidate with the latest `created_at`; ties go to the higher run number,
then the higher run id. The other candidates are counted as earlier attempts. When there are more
than one, the Note starts with "Attempt K since ...; previous: #n status, ...".

## Status mapping

| GitHub status / conclusion | Shown as |
|---|---|
| no matching run | not_started |
| queued, waiting, requested, pending | queued |
| in_progress | running |
| completed + success | succeeded |
| completed + failure, timed_out, startup_failure | failed |
| completed + cancelled | cancelled |
| completed + skipped, neutral | skipped |
| completed + action_required, or status action_required | action_required |
| anything else | unknown |

Rows are sorted by failed, action_required, running, queued, not_started, cancelled, unknown,
skipped, succeeded, then by description.

The overall state is "Nothing monitored" (no items), "Running" (any item queued, running or not
started), "Finished with failures" (all done, and any failed, action_required or cancelled), or
"Finished".

For a failed run the Note shows the first failed job and its first error line from the job log
(or the failed step). Notes are fetched at most 4 per cycle and cached for good, because a
completed attempt never changes.

An item is **stale** when its last successful fetch is older than 3 refresh intervals, or when it
was never fetched and has existed for more than 2 intervals. Stale items get a
"[stale: last update Ns ago]" note and are listed in the summary's `stale_items`.

## Rate limit behaviour

- One GitHub request per distinct (repository, workflow, branch, event, since) per cycle. Items
  that differ only by `title_contains` or `description` share it. At most 5 pages of 100 runs.
- Conditional requests (ETag / If-None-Match): an unchanged result is a 304, which GitHub does not
  count against the rate limit.
- Cycles never overlap. With no items, the refresher makes no GitHub calls.
- When fewer than 10% of the rate limit remain, the refresh interval doubles each cycle (up to 120 s)
  until more than 20% remain again. The page and the summary show this.
- On a 403/429 with `Retry-After` or a secondary rate limit message, that query is skipped until
  `Retry-After` (default 60 s) has passed. Other repositories keep refreshing.
- Adding, updating or removing an item, or changing since, refreshes the affected items right away.

## Tests

```bash
build/_build/_venv/bin/python -m pytest github_ui/tests -m unit
```

The integration test runs one refresh against real GitHub. It is skipped unless
`GITHUB_UI_IT_OWNER`, `GITHUB_UI_IT_PAT`, `GITHUB_UI_IT_REPO` and `GITHUB_UI_IT_WORKFLOW_FILE` are set:

```bash
build/_build/_venv/bin/python -m pytest github_ui/tests -m integration
```
