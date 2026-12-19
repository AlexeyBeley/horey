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
  back to the provisioning API.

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

`mcp_tools.py` registers read-only tools for horey.mcp, named `grafana_api_<tool>`, for debugging production problems.
They send GET requests only, or POST to `/api/ds/query` and `/api/v1/eval`, which change nothing.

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
    grafana_api/tests/test_notification_policy.py
```

The files are listed because `test_grafana_api.py` and `test_panel.py` read the live configuration below when they are
collected. To use the build venv (`build/_build/_venv`) instead, install horey.grafana_api and horey.mcp into it first
(`bash build/create_wheel.sh grafana_api`, then `build/_build/_venv/bin/python -m pip install
build/_build/grafana_api/dist/*.whl`, the same for `mcp`, plus `pip install mcp pytest`): the tests import the installed
packages.

`tests/test_grafana_api.py` runs against a live Grafana configured in `grafana_api_configuration_values.py` in the
`ignore` directory next to the repository. Its dashboard, folder and data source tests are marked `grafana_live`, never
`unit`: they read from that Grafana and create dashboards and folders there. Run them explicitly with
`-m grafana_live`, only against a non production Grafana. The live alert rule and contact point tests are skipped by
default: run them only against a non production Grafana running the latest release. The live contact point test creates, updates
and deletes `contact-point-horey`. It never tests the contact point, because a test sends a real notification.
