# horey.grafana_api

Python client for the Grafana HTTP API: dashboards, folders, data sources and Grafana managed alert rules.

## Requirements

- The latest Grafana release (verified against v13.4.0). Alert rules and folders use the Grafana App Platform
  (Kubernetes style) APIs: `rules.alerting.grafana.app/v1beta1` and `folder.grafana.app/v1`. Older Grafana versions
  and the legacy ruler and provisioning APIs are not supported: e.g. Grafana 13.0 serves only
  `rules.alerting.grafana.app/v0alpha1`, every alert rule call returns 404 there.
- A service account token allowed to read and write folders and alert rules.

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
  `provision_alert_rules`.
- The comparison ignores what the server adds or rewrites: server metadata and annotations, durations in another
  form (`"300s"` equals `"5m"`, `"10m0s"` equals `"10m"`), a dropped `"for": "0s"`, the `datasourceUID` the server
  omits for the server side expressions, default fields in the expression models. Re-provisioning the same
  `AlertRule` objects after a run (they hold the server copies then) works too.
- Single rules: `provision_alert_rule(rule)`, `get_alert_rule_raw(name)`, `delete_alert_rule(name)` and
  `init_alert_rules(folder_uid=..., group=...)`.
- HTTP errors raise `GrafanaAPIError` (a `RuntimeError`) with `status_code`, `response_text`, `method` and the
  relative `request_path`. 500, 502, 503 and 504 are retried every `retry_sleep_time` seconds for up to
  `retry_timeout` seconds, then `TimeoutError` is raised.

## Tests

Offline unit tests, the Grafana API is mocked:

```bash
build/_build/_venv/bin/python -m pytest -m unit grafana_api/tests/test_alert_rule.py \
    grafana_api/tests/test_grafana_api_alert_rules.py grafana_api/tests/test_mcp_tools.py
```

`tests/test_grafana_api.py` runs against a live Grafana configured in `grafana_api_configuration_values.py` in the
`ignore` directory next to the repository. The live alert rule tests are skipped by default: run them only against a
non production Grafana running the latest release.
