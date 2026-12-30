# horey.opensearch_api

An OpenSearch REST client (`OpensearchAPI`), its MCP tools, and the OpenSearch REST snapshot provider.

## Configuration

`OpensearchAPIConfigurationPolicy`: `server_address` (e.g. `https://search.horey.com`), `user`, `password` (basic auth),
optionally `token`. MCP: files `opensearch_api_configuration[_<suffix>].json` in the configurations directory.

## The client

- `OpensearchAPI(configuration, read_only=False, request_timeout=60, retry_attempts=3)`.
- Every request goes through `send`: the timeout per request (never past `deadline`, a monotonic time when set: a request
  or a retry that would pass it raises `OpensearchDeadlineError` before it is sent), retries with exponential backoff
  on 429, 502, 503 and 504 (`Retry-After` honored), and typed errors: `OpensearchAPIError` with the status code, method,
  path and a sanitized excerpt of the body (no credentials, no email addresses).
- `get_json(path, params)` returns the parsed JSON (a non-JSON answer is an `OpensearchAPIError`).
- `requests_total`, `requests_in_flight`, `max_in_flight`: counters for tests and load checks.

### The read-only guard

With `read_only=True`, `check_read_only` refuses every request that could change OpenSearch before it is sent
(`OpensearchReadOnlyError`):

- GET only on the read endpoints: `/`, `_cluster/health|settings|stats|pending_tasks|state|allocation/explain`, `_cat/*`,
  `_nodes*`, `_tasks`, `_snapshot*`, templates, data streams, aliases, an index's mapping / settings / stats / aliases,
  the ISM, rollup, transform, snapshot management, alerting, notifications and security read APIs, and the Dashboards
  saved objects search; `_refresh`, `_flush` and every other GET with an effect are refused;
- POST only to `_search`, `_count`, `_msearch`, `_mget`, the scroll API and a monitor's `_execute?dryrun=true`;
- DELETE only to clear a scroll; PUT and PATCH never.

The MCP tools and the snapshot provider use read-only clients.

## Read-only inspection methods

`OpensearchReadsMixin` (`opensearch_reads.py`, mixed into `OpensearchAPI`): `get_cluster_info`, `get_cluster_settings`,
`list_nodes`, `get_nodes_stats`, `list_plugins`, `list_shards`, `explain_allocation`, `list_tasks`, `get_index_settings`,
`get_index_stats`, `get_index_mappings`, `list_aliases`, `list_data_streams`, `get_index_templates` (composable, component
and legacy, full bodies), `get_index_management_policy`, `explain_index_management`, `list_index_management_jobs`,
`list_snapshot_repositories`, `list_snapshots`, `list_security(kind)` (password hashes dropped), `get_authinfo`,
`list_saved_objects`, `get_masked_notification_channels` (webhook URLs, tokens and header values as host + sha256),
`search_monitors` and `execute_monitor_dry_run` (`_execute?dryrun=true`: no action is sent).

An endpoint the cluster does not have (400, 404, 405, 501: a plugin that is not installed, an older version) returns
`{"not_available": true, "status_code", "request", "message"}` instead of raising.

## MCP tools

`opensearch_api_<tool>`, each with `configuration_name` (see `opensearch_api_list_configurations`): `get_cluster_health`,
`list_indices`, `list_monitors` (compact by default, `limit` / `offset` pages with `next_offset`), `get_monitor`,
`list_alerts`, `list_index_management_policies`, `list_index_templates`, `list_notification_channels`, `search` (also
`timeout_seconds` and `request_cache`), `count`, `get_index_mapping` (`raw=True`: the full mappings with a hash per index),
`download_logs` (to a local file), and the raw inspection tools: `get_cluster_info`, `get_cluster_settings`, `list_nodes`,
`get_nodes_stats`, `list_plugins`, `list_shards`, `explain_allocation`, `get_index_settings`, `get_index_stats`,
`list_aliases`, `list_data_streams`, `get_index_templates`, `get_index_management_policy`, `explain_index_management`,
`list_index_management_jobs`, `list_tasks`, `list_snapshot_repositories`, `list_snapshots`, `list_security_roles`,
`list_security_role_mappings`, `list_security_users`, `list_security_tenants`, `list_security_action_groups`,
`list_saved_objects`, `get_notification_channels` (masked) and `execute_monitor_dry_run`. Requests time out after 30 s;
long strings are cut and every answer fits the output limit (lists say `truncated`).

## Snapshot provider

`snapshot_provider.OpenSearchSnapshotProvider`: the OpenSearch REST provider of the snapshot feature
(horey.snapshot_contract; horey.snapshot_api joins it with the AWS provider of horey.infrastructure_api as the
`opensearch` product). Sections, one file per item, a resumed call continuing the stored index / monitor / tenant /
repository lists:

| section | files |
|---|---|
| cluster | info, health (per index), settings (persistent, transient, defaults), nodes, plugins, shards, allocation, tasks, nodes stats |
| indices | the list, per index its settings (volatile ones dropped), mapping hash (the mapping stored once per hash), aliases, stats; templates; data streams |
| ism | policies, explain, rollups / transforms / snapshot management |
| alerting | monitors, their dry runs at the anchor (`_execute?dryrun=true`: no action sent), alert counts, workflows, notification channels (secrets as host + sha256) |
| security | roles, role mappings, internal users (no password hashes), tenants, action groups |
| dashboards | saved objects per tenant (the `securitytenant` header) and type |
| backups | repositories and their newest snapshots |
| data | per data index the documents before the anchor; per day of the anchored window (`data_window_days`, default 7) the count, each fingerprint field's values, the job ids |
| live | the documents of the last minutes before now, took |

Options (`snapshot_options.OpenSearchSnapshotOptions`, recorded in the manifest): concurrency (2), request timeout
(30 s), max runtime per call (50 s), index include / exclude, `data_window_days`, `include_data`, `target_version`,
`kind`, `allow_unsupported_version`, `allow_yellow_cluster`, and the target's `profile` (`SnapshotProfile`: index
patterns, timestamp / fingerprint / job id fields, known oddities, live check, thresholds; no horey default).

Load safeguards: every request holds one of the endpoint's process-wide slots (at most 2 in flight), each search a
governor permit (halved on HTTP 429, slow or timed out searches, a search queue), `max_concurrent_shard_requests=1`, a
pause as long as each search's took, the request cache on closed days, and the data sections stop (the snapshot fails)
when the cluster is red, yellow (unless allowed) or has pending cluster tasks.

Preflight (`snapshot_preflight`): the gate (connection, credentials, version >= 3.7, the server's time) and one REST
check per route the capture reads, plus the profile's fields in the newest data index; 400 / 404 are not_available
(not blocking), 401 / 403 / 5xx / timeouts fail with the permission needed and a fix. Health (`snapshot_health`) and
compare (`snapshot_compare`) cover the categories of `snapshot_findings`; version-pair rules (`snapshot_rules`) are
generic: the specifics of an upgrade are added from the OpenSearch release notes, never invented. `testing/opensearch_fake`
is a deterministic fake cluster for these tests and horey.snapshot_api's.
