# horey.grafana_api

Python client for the Grafana HTTP API: dashboards, folders, data sources, Grafana managed alert rules and contact
points.

## Requirements

- The latest Grafana release (verified against v13.4.0). Alert rules, folders and contact points use the Grafana App
  Platform (Kubernetes style) APIs: `rules.alerting.grafana.app/v1beta1`, `folder.grafana.app/v1` and
  `notifications.alerting.grafana.app/v1beta1`. Older Grafana versions and the legacy ruler and provisioning APIs are
  not supported: e.g. Grafana 13.0 serves only `rules.alerting.grafana.app/v0alpha1`, every alert rule call returns 404
  there.
- A service account token allowed to read and write folders, alert rules and contact points (and to test contact
  points, for `test_receiver`).
- The read-only MCP tools (see MCP tools) also work with Grafana 12: where an App Platform API is not served they fall
  back to the provisioning API. Folder and dashboard listing negotiate the API version too (`folder.grafana.app` v1, then
  v1beta1, then `/api/folders`; `dashboard.grafana.app` v1, then v1beta1, then `/api/search`), the variant that answered
  is in `grafana_api.api_variants`.
- Snapshots and upgrade comparisons (see below) support Grafana 12.2.1 and every later release.

## Configuration

```python
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.grafana_api_configuration_policy import GrafanaAPIConfigurationPolicy

configuration = GrafanaAPIConfigurationPolicy()
configuration.server_address = "https://grafana.horey.com"
configuration.token = "token-horey"
grafana_api = GrafanaAPI(configuration=configuration)
```

`grafana_api.namespace` is `"default"`: organization 1 of a self-hosted Grafana.

## Alert rules

`provision_alert_rules` reconciles all the rules of one folder and rule group: it creates the missing ones, updates
the changed ones, leaves the equal ones untouched and deletes the group's rules that are not in the list. The group
is the ownership boundary: rules of other groups and folders are never changed, and a rule name used by another
group or folder raises before anything is written.

```python
from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.grafana_api import GrafanaAPI

# 1. The folder: found by title, created if missing. Returns its uid.
folder_uid = grafana_api.provision_folder("Folder Horey")

# 2. The expressions. A data source query, reduced to one number, compared to a threshold.
#    Exactly one expression is the alert condition (source=True): non-zero means firing.
datasource = grafana_api.get_datasource("ds-horey")
expressions = {
    "A": GrafanaAPI.build_alert_query_expression(
        datasource, "SELECT COUNT(*) AS value FROM table_horey WHERE $__timeFilter(time)", "A",
        relative_time_from="10m"),
    "B": GrafanaAPI.build_alert_reduce_expression("B", "A", reducer="last", mode="replaceNN", replace_with_value=0),
    "C": GrafanaAPI.build_alert_threshold_expression("C", "B", "lt", [1], source=True),
}
# Several conditions are combined with a math expression, e.g.
# GrafanaAPI.build_alert_math_expression("E", "$B < 1 && $D > 0", source=True)

# 3. The rule. metadata.name is the rule uid: deterministic, so provisioning is idempotent.
rule = AlertRule({
    "metadata": {"name": AlertRule.generate_uid("rule-horey", "target-horey")},
    "spec": {
        "title": "Rule Horey - no results for target-horey",
        "trigger": {"interval": "5m"},
        "for": "0s",
        "noDataState": "Ok",
        "execErrState": "Error",
        "labels": {"severity": "critical"},
        "annotations": {"summary": "No results for target-horey"},
        "notificationSettings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"},
        "expressions": expressions,
    },
})

# 4. Dry run first: the server validates every write and stores nothing.
result = grafana_api.provision_alert_rules([rule], folder_uid, "group-horey", dry_run=True)

# 5. Apply.
result = grafana_api.provision_alert_rules([rule], folder_uid, "group-horey")
# {"created": ["rule-horey-target-horey"], "updated": [], "unchanged": [], "deleted": []}
```

Notes:

- `provision_alert_rules` sets the folder, the group and the group index (the position in the list) on every rule
  and validates all of them before the first request. The rules of a group share one `trigger.interval`, a multiple
  of 10s.
- An empty list deletes the whole group (`delete_stale=True`, the default). `delete_stale=False` keeps the rules
  that are not in the list.
- The folder and the contact point (`notificationSettings.receiver`) must exist. Neither is created by
  `provision_alert_rules`: use `provision_folder` and `provision_receiver` (see Contact points).
- The comparison ignores what the server adds or rewrites: server metadata and annotations, durations in another
  form (`"300s"` equals `"5m"`, `"10m0s"` equals `"10m"`), a dropped `"for": "0s"`, the `datasourceUID` the server
  omits for the server side expressions, default fields in the expression models. Re-provisioning the same
  `AlertRule` objects after a run (they hold the server copies then) works too.
- Single rules: `provision_alert_rule(rule)`, `get_alert_rule_raw(name)`, `delete_alert_rule(name)` and
  `init_alert_rules(folder_uid=..., group=...)`.
- HTTP errors raise `GrafanaAPIError` (a `RuntimeError`) with `status_code`, `response_text`, `method` and the
  relative `request_path`. 500, 502, 503 and 504 are retried every `retry_sleep_time` seconds for up to
  `retry_timeout` seconds, then `TimeoutError` is raised.

## Contact points

A contact point (API resource `receivers`) has a title and a list of integrations, e.g. an Amazon SNS topic.
`provision_receiver` creates it when no contact point has its title, updates it when it differs and leaves it untouched
when it is equal. **The title is the identity**: alert rules reference a contact point by its title
(`notificationSettings.receiver`), and so do notification policies. An existing contact point keeps its uid.
`provision_receiver` never renames or deletes a contact point.

```python
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.receiver import Receiver

# The message template renders a JSON document: coll.Dict builds it, data.ToJSON escapes the values.
integration = GrafanaAPI.build_sns_integration(
    "arn:aws:sns:us-east-1:123456789012:topic-horey",
    subject="{{ .CommonLabels.alertname }}",
    message='{{ coll.Dict "status" .Status "alerts" (len .Alerts) | data.ToJSON }}',
)
receiver = Receiver.new("contact-point-horey", [integration])

# 1. Dry run first. Client side only: the server ignores dryRun for contact points (it would write), so the dry run
#    reads and compares, logs what would happen and sends no write request.
result = grafana_api.provision_receiver(receiver, dry_run=True)

# 2. Apply.
result = grafana_api.provision_receiver(receiver)
# "created" the first time, "unchanged" when nothing differs, "updated" after a change, e.g. of the subject.

# 3. Alert rules use the contact point by its title:
#    "notificationSettings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"}

# 4. Optional. WARNING: test_receiver sends a REAL notification (publishes to the topic), once per integration.
results = grafana_api.test_receiver("contact-point-horey")
# [{"status": "success", "duration": "..."}]: a failed delivery is "failure" with an "error", not an exception.
```

Notes:

- SNS credentials: `build_sns_integration` deliberately has no access or secret key parameters. Grafana publishes
  with the default AWS credentials chain of the Grafana server (environment, shared config, ECS task role, instance
  profile) and, with `role_arn`, assumes that role through STS. The Grafana server needs permission to publish to the
  topic.
- `sigv4.region` must be the topic's region: SNS accepts a publish only in the topic's own region.
  `build_sns_integration` takes the region from the ARN and rejects a different `region`.
- Saving does not call AWS: Grafana accepts the ARN of a topic that does not exist. A wrong topic, region or
  permission shows only when a notification is sent, or with `test_receiver`.
- `Receiver.new(title, integrations, uid="contact-point-horey")` chooses the uid of a new contact point: a DNS-1123
  subdomain of at most 40 characters. A uid used by a contact point with another title raises before anything is
  written. Without a uid the server generates one.
- Contact points provisioned from files or imported (provenance `file` or `converted_prometheus`) are never changed:
  `provision_receiver` raises.
- The comparison ignores what the server adds: the uid, annotations, integration uids, `secureFields`, empty settings
  (missing, `null`, `""`, `{}` and `[]` are equal) and numbers in another form (`1` equals `1.0`). Only the paths of the
  differences are logged, never the values.
- Secret settings (e.g. `sigv4.secret_key`, if you set static keys yourself) can not be read back: a stored secret
  counts as equal, so a change of only a secret value is not detected. Updates keep the stored secrets. Secret values
  are never logged, put in errors or returned.
- Single contact points: `find_receiver_by_title(title)`, `init_receivers(title=...)`, `get_receiver_raw(uid)`,
  `delete_receiver(uid)` (one used by notification policies or alert rules can not be deleted: `GrafanaAPIError` 409)
  and `test_receiver_integration(uid, integration)` (`None` instead of the uid tests an integration that is not saved,
  also a REAL notification).

## MCP tools

`mcp_tools.py` registers tools for horey.mcp, named `grafana_api_<tool>`, for debugging production problems.
They never change Grafana: GET requests only, or POST to `/api/ds/query` and `/api/v1/eval`, which change nothing. The
snapshot tools are horey.snapshot_api's (see Snapshots and upgrade comparison).

| Area | Tools |
|---|---|
| Dashboards and panels | `list_dashboards`, `list_folders`, `search_dashboards`, `get_dashboard`, `get_panel_data`, `get_dashboard_url`, `get_variable_options`, `list_annotations` |
| Data sources | `list_datasources`, `query_datasource`, `query_datasources`, `check_datasource_health`, `get_server_info` |
| Alert rules | `list_alert_rules`, `get_alert_rule`, `list_alert_states`, `get_alert_state_history`, `evaluate_alert_rule` |
| Notifications | `list_contact_points`, `get_contact_point`, `get_notification_policies`, `list_alertmanager_alerts`, `list_silences` |

- Outputs are compact and stay under about 20,000 characters (`mcp_formatting.py`): lists take a `limit` and say
  `truncated` when cut. `get_dashboard` lists the panels of a large dashboard without their targets: call it again with
  `panel_id`.
- No secrets or personal data: contact point settings are allowlisted per integration type (`secure_fields` names the
  stored secrets), email addresses and URLs in free text (annotations, comments, summaries, label values) are replaced,
  and credentials in error messages are redacted.
- Times: `"now"`, `"now-<n>[s|m|h|d|w]"`, epoch milliseconds or ISO 8601 (`time_utils.py`). Returned as ISO 8601 UTC.
- Template variables are formatted for each data source as Grafana does (`template_variables.py`): CloudWatch dimension
  values become lists and logGroups entries are expanded per value, InfluxQL and Prometheus get escaped regexes, SQL
  quoted lists. The format modifiers `${var:csv}`, `:pipe`, `:regex`, `:singlequote`, `:doublequote`, `:sqlstring`,
  `:json`, `:raw`, `:text` and `:queryparam` work. `$__all` takes the `allValue`, a custom variable's options, or a
  query variable's values from its data source (as `get_variable_options` lists them). When they can not be resolved,
  the tool says to pass `variables` and sends nothing.
- A saved variable value that is not one of the variable's options is replaced as Grafana's dashboard does when it
  loads (scenes `MultiValueVariable`): the saved values still among the options, else the first option (All with
  "default to All"); `$__all` on a variable without include All is the first option. `get_panel_data` warns about it,
  `get_variable_options` returns the replacement as `fallback_value`. Values passed in `variables` are never replaced.
- CloudWatch Logs `logGroups` are sent with `name` = the log group name, also when the variable value or the caller
  gives the ARN: Grafana passes `name` to StartQuery as `logGroupNames`.
- A refId whose frames have no rows is reported in `no_data_ref_ids`, with the labels of the empty frames in
  `empty_series`. Known errors (e.g. too many CloudWatch log groups) get a `hint`.
- `get_notification_policies` follows Grafana's three routing modes: `rule_uid` routes a rule's alerts by its
  notification settings (a contact point set on the rule bypasses the tree; a named routing tree, `tree_name`, is
  matched instead of the default tree); `labels` alone match the default tree.
- Alert annotations of `list_annotations` carry the `rule_uid` (`rule_deleted` when the rule no longer exists).
- Grafana 12 serves only `v0alpha1` of the notifications API: contact points, notification policies and time intervals
  fall back to `/api/v1/provisioning/...`, and `evaluate_alert_rule` reads the rule from
  `/api/v1/provisioning/alert-rules/{uid}`.
- Each tool calls a `GrafanaAPI` method, usable directly: e.g. `get_panel_data_details`, `get_variable_options`,
  `get_alert_state_history`, `get_alertmanager_alerts`, `get_silences`, `get_contact_points`,
  `get_notification_policy_tree`, `get_notification_routing`, `get_time_intervals`, `evaluate_alert_rule`, `get_annotations`,
  `check_datasource_health`, `get_server_health`, `search_dashboards`, `find_dashboard_panels`, `build_queries`.

## Snapshots and upgrade comparison

**Moved in grafana_api 2.0.0.** The snapshot tools, the engine and the command line are now in horey.snapshot_api
(tools, CLI, targets) and horey.infrastructure_api.snapshot_engine (storage, runs, compare, health); grafana_api keeps
the Grafana provider (`snapshot_provider.py`, `snapshot_compare.py`, `snapshot_health.py`, `snapshot_findings.py`,
`snapshot_report.py`). The tools were renamed, no alias kept: `grafana_api_snapshot_create` ->
`snapshot_api_grafana_create`; `grafana_api_snapshot_status` / `_list` / `_get` / `_health` / `_compare` /
`_get_finding` / `_delete` -> `snapshot_api_status` / `snapshot_api_list` / ... (the product is read from the
snapshot). The Grafana instance is a target: `snapshot_api_configuration[_<suffix>].json` with `"product": "grafana"` and
`providers.grafana.configuration_name`. Snapshot files, manifests, finding ids, reports and
`HOREY_GRAFANA_SNAPSHOTS_DIR` are unchanged: snapshots taken before still load and compare.

Before a Grafana upgrade, take a snapshot; after it, take a snapshot that replays the first one exactly; compare them.
The comparison tells whether anything users rely on changed (dashboards, panels, template variables, the data panels
return, data sources, plugins, alerting) and separates regressions from expected upgrade changes, changes made by
people between the snapshots and problems that existed already. Grafana is never changed: a snapshot sends GET
requests, and POST only to `/api/ds/query` and the alert rule evaluation (`/api/v1/eval`).

### How it works

- **Deterministic capture.** Every panel's window is absolute: the dashboard's default time range resolved against an
  anchor, by default an hour before the capture rounded down to 5 minutes (late data has landed by then), with the
  panel's relative time and time shift applied as Grafana applies them. Grafana's date math is resolved as the browser
  does it (`now-1d/d`, `now/w` with the dashboard's week start, `now/fy` with its fiscal year start month, IANA time
  zones; a `browser` time zone is handled as UTC and reported). `intervalMs` is computed as Grafana does (window,
  `maxDataPoints` 1000 or the panel's, the panel's min interval or the data source's `timeInterval`). The queries are
  built as `get_panel_data` builds them and sent one request per panel, the hidden targets left out.
- **Replay.** A snapshot taken with a baseline reuses the baseline's dashboard list, anchor, per panel windows,
  `intervalMs` / `maxDataPoints` and the variable values the panels used. It also records how each variable resolves
  now: a difference is a finding of its own (`variable_resolution_changed`), not noise in the data. Dashboards added
  since the baseline are captured with their own windows against the baseline anchor and marked new; dashboards that
  no longer exist are marked missing. Alert rules are evaluated at the (baseline) anchor.
- **Live check.** Each panel's queries are also run over the last minutes (`now-15m` to `now-2m`): whether data is
  flowing. Only the presence of data and errors are compared, never values.
- **Fingerprints.** Per data frame: name, refId, fields (name, type, labels, unit, display name), row count, statistics
  (count, nulls, min, max, sum, avg, first, last; distinct counts and hashes of strings), a schema hash and a values hash
  on values rounded to 12 significant digits. Raw rows are stored compressed (newest 10,000 rows per frame, 5 MB per
  panel at most), except log rows (logs panels and log frames), unless `store_log_rows`.
- **Comparison.** Items are matched by uid (data sources, dashboards, alert rules, plugins by id), panels by dashboard
  and panel id, results by refId, variables by name, contact points by uid then title. Each finding has a category, a
  severity (critical, major, minor, info) and a classification; identical findings at many locations are grouped.

### Agent workflow (MCP)

1. `snapshot_api_grafana_create(label="before-upgrade")`. Every call returns within `max_runtime_seconds` (10 to 600,
   default 50). While `status` is `"incomplete"`, call `snapshot_api_grafana_create` again with the arguments in
   `next_call` (they hold the `snapshot_id`; every other option is read from the snapshot) until it is `"complete"`.
   Nothing runs between calls: what `snapshot_api_status` shows is the whole state.
2. `snapshot_api_health(snapshot_id=...)`: the problems that exist before the upgrade and the upgrade risks
   (Angular or deprecated plugins, panel types Grafana migrates, unsigned plugins, old schemas; `target_version="13.4.0"`
   adds plugins that do not support it).
3. Upgrade Grafana. Do not restart the MCP server: the snapshots live in a temporary directory.
4. `snapshot_api_grafana_create(label="after-upgrade", baseline_snapshot_id=<the before snapshot id>)`, repeated with
   `next_call` until complete.
5. `snapshot_api_compare(before_snapshot_id=..., after_snapshot_id=...)`: verdict, headlines, counts, warnings
   and a page of findings (`offset`, `next_offset`). Pre-existing problems and improvements are hidden by default
   (`classifications=["pre_existing"]` shows them).
6. `snapshot_api_get_finding(comparison_id=..., finding_id=...)`: the full finding with its evidence (the
   fragments of the snapshot files on both sides), a link to the panel at the captured window and next steps, e.g.
   `grafana_api_get_panel_data(dashboard_uid='dashboard-horey', panel_id=2, time_from='1797710700000',
   time_to='1797732300000', variables={'host': ['host-horey-1']}, max_data_points=1000, interval_ms=20000)`, which runs
   the panel's queries exactly as the snapshot did, `grafana_api_check_datasource_health` or
   `grafana_api_query_datasources` with the stored queries (`snapshot_api_get` reads any snapshot file).
7. Optionally take another after snapshot later (e.g. the next day) and compare it with the before snapshot too.

Verdict: **FAIL** when there is a critical regression or a critical unexplained difference, **WARN** for a major one or
a partial comparison (an incomplete snapshot, corrupted files), **PASS** otherwise.

Classifications:

| Classification | Meaning |
|---|---|
| `regression` | Fine before, a problem after: a new error, data lost, a data source unhealthy, a panel / dashboard / rule / plugin missing, a variable now invalid, live data stopped. |
| `unknown` | A difference no rule explains. Data findings are `unknown` too when the after snapshot is not a replay of the before one. |
| `environment_change` | Explained by something other than the upgrade: a dashboard edited between the snapshots (its version changed), data source settings changed, a metrics retention rollup crossed between the captures, a baseline window too close to its capture (late data), queries built differently by another horey version. |
| `expected_upgrade_change` | Inherent to an upgrade: Grafana version and commit, core plugin versions, `schemaVersion` and `pluginVersion` bumped by migrations, feature toggle defaults, new built-in plugins. |
| `pre_existing` | The same problem on both sides (the same error text once volatile values are masked). |
| `improvement` | A problem before, fine after. |
| `current_state` | A health check finding of one snapshot. |

Categories, their defaults and what to look at (`snapshot_findings.CATEGORIES`, table driven: severities can be
overridden with `CompareOptions(severity_overrides=...)`):

| Category | Severity | Classification | Likely causes, next steps |
|---|---|---|---|
| `server_version_changed` | info | expected_upgrade_change | |
| `server_edition_changed` | major | unknown (expected with `intended_edition_change`) | licensing and features |
| `server_database_unhealthy` | critical | regression (pre_existing if it was unhealthy) | Grafana logs, database connectivity |
| `feature_toggle_changed` | minor | expected_upgrade_change | the release notes of the toggle |
| `plugin_added` / `plugin_removed` | info / critical if used, else minor | expected_upgrade_change / regression | reinstall the plugin or migrate the panels |
| `plugin_version_changed` | info (minor if its panels have findings) | expected_upgrade_change | the plugin's changelog |
| `datasource_missing` | critical | regression | provisioning, permissions |
| `datasource_settings_changed` | minor | environment_change | who changed it |
| `datasource_health_degraded` | critical | regression (pre_existing if it was failing) | `grafana_api_check_datasource_health`; network, credentials, plugin version |
| `folder_missing` / `folder_renamed` | major / minor | regression / environment_change | |
| `dashboard_missing` / `dashboard_added` | critical / info | regression / environment_change | provisioning, permissions, the dashboard API |
| `dashboard_edited_between_snapshots` | info | environment_change | meta updatedBy / updated |
| `dashboard_schema_migrated` | info | expected_upgrade_change | |
| `dashboard_definition_changed` | major | unknown (the version did not change: a server-side migration?) | inspect the diff |
| `panel_missing` / `panel_type_changed` / `panel_plugin_missing` | critical / major / critical | regression / expected_upgrade_change / regression | check the migrated panel visually; install or migrate |
| `panel_definition_changed` | minor (migration) or major | expected_upgrade_change or unknown | inspect the diff |
| `library_panel_changed` / `library_panel_missing` | major / critical | unknown / regression | |
| `variable_definition_changed` / `variable_options_changed` | minor (major if the current value is now invalid) | unknown | `grafana_api_get_variable_options` |
| `variable_now_invalid` | major | regression | `grafana_api_get_variable_options` |
| `variable_resolution_error_new` | critical | regression | data source permissions, plugin version |
| `query_error_new` | critical | regression | reproduce with `grafana_api_get_panel_data` over the window; data source health, plugin version |
| `query_error_changed` / `query_error_resolved` | minor / info | unknown / improvement | compare the masked messages |
| `capture_error_new` | critical | regression | the error type |
| `no_data_new` | critical (major if the panel's other refIds return data) | regression | the window, the pinned variables, the data source |
| `data_returned_again` | info | improvement | |
| `series_set_changed` | major | unknown | labels or frame names changed by a plugin? |
| `frame_schema_changed` | major | unknown (expected when the data source plugin version changed) | overrides and transformations may break |
| `row_count_changed` / `values_changed` | major | unknown (environment_change for late data and retention) | |
| `tiny_numeric_differences` | info | expected_upgrade_change | within the tolerance (1e-9 relative and absolute) |
| `live_data_stopped` | major | regression | is data flowing after the upgrade? |
| `query_duration_regressed` | minor | unknown | at least 3x slower and at least 2 s |
| `alert_rule_missing` / `alert_rule_changed` | critical / major | regression / unknown (environment_change when edited) | `grafana_api_get_alert_rule` |
| `alert_rule_evaluation_changed` | major (critical if it now fails) | unknown / regression | `grafana_api_evaluate_alert_rule` |
| `contact_point_missing` / `contact_point_changed` | critical / major | regression / unknown | |
| `notification_policy_changed` | major | unknown | `grafana_api_get_notification_policies` |
| `time_interval_changed` / `template_changed` | minor | unknown | |
| `tool_query_build_changed` | minor | environment_change | the horey versions differ |
| `retention_rollup` | info | environment_change | compare sooner after the baseline |

### Library

The engine is horey.infrastructure_api's (install horey.snapshot_api, or horey.infrastructure_api, next to grafana_api):

```python
from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.snapshot_compare import CompareOptions
from horey.grafana_api.snapshot_provider import GRAFANA_DESCRIPTOR, GRAFANA_STORAGE_SETTINGS, GrafanaSnapshotProvider, SnapshotOptions
from horey.infrastructure_api.snapshot_engine.compare import SnapshotComparator
from horey.infrastructure_api.snapshot_engine.health import health_check
from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage

storage = SnapshotStorage(GRAFANA_STORAGE_SETTINGS, "/var/lib/horey/grafana-snapshots")   # default: the system temp directory
provider = GrafanaSnapshotProvider(GrafanaAPI(configuration), "grafana_api_configuration_horey.json")
snapshotter = Snapshotter(provider, storage, configuration_name="grafana_api_configuration_horey.json")

before = snapshotter.create("before-tag-horey", SnapshotOptions(context={"image_tag": "tag-horey"}))
problems = health_check(storage, GRAFANA_DESCRIPTOR, before.id, target_version="13.4.0")
# ... update the Grafana service, wait until it is healthy ...
after = snapshotter.create("after-tag-horey", SnapshotOptions(), baseline_id=before.id)
comparison = SnapshotComparator(storage, GRAFANA_DESCRIPTOR).compare(before.id, after.id, CompareOptions())
if comparison.verdict == "FAIL":
    ...  # notify, stop the rollout: the pipeline decides
```

Without `max_runtime_seconds` a library call runs until the snapshot is complete; with it, call `create` again with
`snapshot_id=snapshot.id` while `snapshot.status == "incomplete"`. `Snapshotter(..., progress_callback=...)` gets
(items done, items known). Options (`SnapshotOptions`, all recorded in the manifest): `dashboard_uids`, `folder_uids`
(subfolders included), `tags` (combined with AND; any of the tags), `include_data`, `include_alerting`,
`include_live_check`, `store_rows`, `store_log_rows`, `max_rows_per_frame` (10,000), `max_bytes_per_panel` (5 MB),
`max_data_points` (1000), `max_variable_options` (500), `max_panels` (2000), `max_window_days` (7: longer windows are cut
to their last 7 days, recorded), `window_from` / `window_to` (one window for every dashboard), `anchor`,
`anchor_lag_minutes` (60), `anchor_granularity_minutes` (5), `live_window_minutes` (15), `live_lag_minutes` (2),
`concurrency` (4 requests at once) and `concurrency_per_datasource` (2), `request_timeout_seconds` (60, 30 in MCP calls),
`request_delay_seconds`, `max_runtime_seconds`, `max_total_seconds` (once used up, the rest is recorded as not captured),
`retry_attempts` (2) and `retry_max_seconds`, `allow_unsupported_version`, `context`. `SnapshotOptions.low_impact()`
sends one request at a time with a pause. 429, 500, 502, 503, 504, timeouts and connection errors are retried with
exponential backoff and jitter; an item that fails (a dashboard, a panel, a variable, a rule) is recorded in its file
and the snapshot carries on. `CompareOptions`: tolerances, masking of volatile values (AWS request ids, also cut ones,
trace ids, UUIDs, timestamps, durations; `mask_patterns` adds regexes), `ignore_paths` (glob patterns over the finding
paths, e.g. `dashboards/*/panels/*/options.legend.*`), `suppressions` (finding ids), `severity_overrides`.

### Command line

The command line is horey.snapshot_api's; `--configurations` is the directory of the target file
(`snapshot_api_configuration.json`, `"product": "grafana"`) and the Grafana configuration file:

```bash
python -m horey.snapshot_api.cli --configurations ./configurations create --product grafana --label before-tag-horey
python -m horey.snapshot_api.cli --configurations ./configurations create --product grafana --label after-tag-horey \
    --baseline 20261220T030700Z-before-tag-horey-3fa2c1
python -m horey.snapshot_api.cli --configurations ./configurations compare 20261220T030700Z-before-tag-horey-3fa2c1 20261220T050700Z-after-tag-horey-9c1d2e
```

`compare` exits with 0 for PASS, 1 for WARN, 2 for FAIL and 3 on an error, so a pipeline can gate on it. The other
commands: `resume`, `status`, `list`, `health`, `report` (a comparison's or a snapshot's health report.md), `delete`,
`export` and `import` (a tar.gz of a complete snapshot, checksums verified on import). `--root` chooses the storage.

### Storage and retention

- MCP: `<system temp>/horey_mcp/grafana_api/snapshots`, the opensearch_api downloads convention. **A restart of the MCP
  server (its container) loses every snapshot**: no persistent storage is provisioned. The MCP server must not restart
  between the before and the after snapshot; upgrading Grafana does not restart it, redeploying the MCP service does.
  The library and the CLI may pass another directory, or set `HOREY_GRAFANA_SNAPSHOTS_DIR`. A marker file records since
  when the storage exists; an unknown snapshot id says so.
- At most **3 snapshots per Grafana server** (identified by the server key: scheme, host, port and path of the address,
  plus the namespace; several configuration files may point at one server), incomplete ones included. Creating one
  more deletes, after the pre-flight check, the oldest snapshot that is not the baseline of a kept one (failed
  snapshots first), never the new snapshot's baseline, with its comparisons; `deleted_by_retention` lists them. Before,
  after and next-day after fit exactly.
- One writer per snapshot: a second call on a snapshot being written fails at once. A new snapshot of a server that
  has an incomplete one fails until that one is continued or deleted.
- Layout of `<root>/<snapshot id>/`: `manifest.json` (options, inputs, progress, counts, errors, the sha256 of every
  file), `server/`, `datasources/`, `folders.json`, `dashboards/<uid>/` (`model.json`, `meta.json`, `summary.json`,
  `panels/<id>.json`, `variables/<name>.json`, `data/<id>.json` and `.rows.json.gz`, `live/<id>.json`),
  `library_panels/`, `alerting/`, `health/findings.json` and `report.md`. Comparisons:
  `<root>/comparisons/<before id>__<after id>/` with `findings.json`, `summary.json` and `report.md`. JSON files have
  sorted keys, directories are 0700 and files 0600.
- No secrets or email addresses are written: data source secrets and secret looking `jsonData` keys are dropped (only
  the names of the secure fields are kept), user info and credential parameters are removed from URLs, contact points
  keep only allowlisted settings, email addresses everywhere (rows included) become consistent hashes, `createdBy` and
  `updatedBy` too.

### Permissions

A pre-flight check runs before anything is created: connectivity (a timeout means a wrong address, the network or a
security group: use a stable address such as the load balancer's DNS name, not a task IP, and let Grafana's side accept
the MCP host's egress address), the credentials (401), the Grafana version and the identity's permissions (403). The
identity needs Viewer on every folder (or org-wide), permission to query the data sources and alerting read
(`include_alerting=False` skips alerting). Data source settings and health checks need data source read permission; a
403 there is recorded as a capture error, not a failure.

### Limitations

- Only what the Grafana API returns is compared: rendering, transformations that run in the browser, Angular panels
  and the frontend's dashboard migrations are not exercised.
- A repeated panel (`repeat`) is captured once, with the repeat variable's full value, not once per value.
- The live check is not deterministic: only whether data and errors come back is compared.
- Data retention: CloudWatch aggregates metrics more coarsely as they age (periods under 60 s after 3 hours, 60 s after
  15 days, 300 s after 63 days, 1 hour after 455 days). Differences explained by such a rollup are classified
  `retention_rollup`; compare within 15 days of the baseline for CloudWatch dashboards.
- A variable value that holds an email address is masked in the files and can not be replayed: it is resolved by
  default in the replay, with a warning.
- Not implemented yet: legacy manual snapshots as the before side, an HTML report, several orgs per snapshot, the
  export and import MCP tools.

## Tests

Offline unit tests, the Grafana API is mocked. From the repository root of a clean checkout, with
[uv](https://docs.astral.sh/uv/) (the horey packages come from the source tree, nothing has to be installed):

```bash
PYTHONPATH=$PWD/grafana_api:$PWD/common_utils:$PWD/configuration_policy:$PWD/h_logger:$PWD/replacement_engine:$PWD/mcp \
uv run --no-project --python 3.13 --with pytest --with requests --with mcp --with pyyaml \
    python -m pytest -m unit -p no:cacheprovider grafana_api/tests/test_alert_rule.py \
    grafana_api/tests/test_grafana_api_alert_rules.py grafana_api/tests/test_receiver.py \
    grafana_api/tests/test_grafana_api_receivers.py grafana_api/tests/test_mcp_tools.py \
    grafana_api/tests/test_mcp_debugging_tools.py grafana_api/tests/test_mcp_bug_fixes.py \
    grafana_api/tests/test_template_variables.py grafana_api/tests/test_time_utils.py \
    grafana_api/tests/test_notification_policy.py grafana_api/tests/test_snapshot_time.py \
    grafana_api/tests/test_snapshot_fingerprint.py grafana_api/tests/test_snapshot_create.py \
    grafana_api/tests/test_snapshot_compare.py grafana_api/tests/test_snapshot_health.py \
    grafana_api/tests/test_snapshot_mcp_tools.py grafana_api/tests/test_snapshot_cli.py
```

The files are listed because `test_grafana_api.py` and `test_panel.py` read the live configuration below when they are
collected. The snapshot tests run against `tests/grafana_fake.py`, an in-memory Grafana answering in the shapes of
Grafana 12.2 and 13 (the versions of `snapshot.TESTED_GRAFANA_VERSIONS`); any write request fails them. To use the build venv (`build/_build/_venv`) instead, install horey.grafana_api and horey.mcp into it first
(`bash build/create_wheel.sh grafana_api`, then `build/_build/_venv/bin/python -m pip install
build/_build/grafana_api/dist/*.whl`, the same for `mcp`, plus `pip install mcp pytest`): the tests import the installed
packages.

`tests/test_grafana_api.py` runs against a live Grafana configured in `grafana_api_configuration_values.py` in the
`ignore` directory next to the repository. Its dashboard, folder and data source tests are marked `grafana_live`, never
`unit`: they read from that Grafana and create dashboards and folders there. Run them explicitly with
`-m grafana_live`, only against a non production Grafana. The live alert rule and contact point tests are skipped by
default: run them only against a non production Grafana running the latest release. The live contact point test creates, updates
and deletes `contact-point-horey`. It never tests the contact point, because a test sends a real notification.
