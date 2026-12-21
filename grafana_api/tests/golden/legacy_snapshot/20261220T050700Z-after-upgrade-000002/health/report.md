# Grafana snapshot health: 20261220T050700Z-after-upgrade-000002

Label `after-upgrade`, Grafana 13.4.0 (Open Source), anchor 2026-12-20T02:05:00Z, status complete.

Counts: {
 "alert_rules": 2,
 "dashboards": 2,
 "dashboards_missing": 0,
 "datasources": 4,
 "folders": 3,
 "library_panels": 1,
 "panels": 14,
 "panels_with_queries": 11,
 "plugins": 11,
 "targets": 16,
 "variables": 7
}

## Problems that exist now

### [critical] Data source cloudwatch-horey is unhealthy: AccessDenied: RequestID: <masked>

- id: `f-c8fa3e87392a`, category `datasource_unhealthy`, current_state
- location: datasource_uid=ds-horey-cw, datasource_name=cloudwatch-horey, datasource_type=cloudwatch
- after: `ERROR`
- likely causes: network, credentials, plugin version
- next step: `grafana_api_check_datasource_health(uid='ds-horey-cw')`

### [major] Alert rule SQL rows is in state Error: pq: column does not exist

- id: `f-585c66f010ff`, category `alert_rule_error_state`, current_state
- location: alert_rule_uid=rule-horey-sql, alert_rule_title=SQL rows

### [major] Alert rule SQL rows evaluation fails: pq: password authentication failed for user grafana-horey

- id: `f-75a929088dc6`, category `alert_rule_evaluation_error`, current_state
- location: alert_rule_uid=rule-horey-sql, alert_rule_title=SQL rows
- next step: `grafana_api_evaluate_alert_rule(uid='rule-horey-sql', now='2026-12-20T02:05:00Z')`

### [major] Contact point contact-point-horey-gone is referenced by notification policy tree user-defined but does not exist

- id: `f-612251446d7f`, category `contact_point_reference_missing`, current_state
- location: contact_point=contact-point-horey-gone, item=notification policy tree user-defined
- next step: `grafana_api_get_notification_policies()`

### [major] Query error on refId B of 'Query 1' (Dashboard Horey SQL): pq: password authentication failed for user grafana-horey (and 4 more)

- id: `f-0f189e8f0aff`, category `panel_query_error`, current_state
- location: datasource_uid=ds-horey-pg, datasource_type=grafana-postgresql-datasource
- link: [open in Grafana](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=1&from=1797721500000&to=1797732300000)
- next step: `grafana_api_get_panel_data(dashboard_uid='dashboard-horey-sql', panel_id=1, time_from='1797721500000', time_to='1797732300000', variables={}, max_data_points=1000, interval_ms=10000)`
- next step: `grafana_api_check_datasource_health(uid='ds-horey-pg')`
- next step: `grafana_api_query_datasources(queries=<the queries in dashboards/dashboard-horey-sql/data/1.json of the after snapshot>, time_from='1797721500000', time_to='1797732300000')`
- occurrences: 5
  - dashboard_title=Dashboard Horey SQL, panel_id=1, panel_title=Query 1, ref_id=B ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=1&from=1797721500000&to=1797732300000))
  - dashboard_title=Dashboard Horey SQL, panel_id=2, panel_title=Query 2, ref_id=B ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=2&from=1797721500000&to=1797732300000))
  - dashboard_title=Dashboard Horey SQL, panel_id=3, panel_title=Query 3, ref_id=B ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=3&from=1797721500000&to=1797732300000))
  - dashboard_title=Dashboard Horey Status, panel_id=4, panel_title=Incidents, ref_id=A ([link](https://grafana.horey.com/d/dashboard-horey-status?viewPanel=4&from=1797710700000&to=1797732300000&var-host=host-horey-1&var-host=host-horey-2&var-limit=10))
  - dashboard_title=Dashboard Horey Status, panel_id=5, panel_title=Mixed, ref_id=B ([link](https://grafana.horey.com/d/dashboard-horey-status?viewPanel=5&from=1797710700000&to=1797732300000))

### [major] Query error on refId A of 'Query 1' (Dashboard Horey SQL): pq: column "missing_column" does not exist (SQLSTATE 42703) (and 2 more)

- id: `f-496c1ccdddf9`, category `panel_query_error`, current_state
- location: dashboard_uid=dashboard-horey-sql, dashboard_title=Dashboard Horey SQL, folder_title=Folder Horey Other, ref_id=A, datasource_uid=ds-horey-pg, datasource_type=grafana-postgresql-datasource
- link: [open in Grafana](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=1&from=1797721500000&to=1797732300000)
- next step: `grafana_api_get_panel_data(dashboard_uid='dashboard-horey-sql', panel_id=1, time_from='1797721500000', time_to='1797732300000', variables={}, max_data_points=1000, interval_ms=10000)`
- next step: `grafana_api_check_datasource_health(uid='ds-horey-pg')`
- next step: `grafana_api_query_datasources(queries=<the queries in dashboards/dashboard-horey-sql/data/1.json of the after snapshot>, time_from='1797721500000', time_to='1797732300000')`
- occurrences: 3
  - dashboard_title=Dashboard Horey SQL, panel_id=1, panel_title=Query 1, ref_id=A ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=1&from=1797721500000&to=1797732300000))
  - dashboard_title=Dashboard Horey SQL, panel_id=2, panel_title=Query 2, ref_id=A ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=2&from=1797721500000&to=1797732300000))
  - dashboard_title=Dashboard Horey SQL, panel_id=3, panel_title=Query 3, ref_id=A ([link](https://grafana.horey.com/d/dashboard-horey-sql?viewPanel=3&from=1797721500000&to=1797732300000))

### [minor] Variable region of Dashboard Horey Status: the saved value gone-horey is not an option, Grafana uses region-horey-1

- id: `f-f1bff4cfda7a`, category `variable_invalid`, current_state
- location: dashboard_uid=dashboard-horey-status, dashboard_title=Dashboard Horey Status, folder_title=Folder Horey, variable=region
- before: `gone-horey`
- after: `region-horey-1`
- next step: `grafana_api_get_variable_options(dashboard_uid='dashboard-horey-status', name='region')`

## Upgrade risks

### [minor] Plugin plugin-horey-angular is Angular based or deprecated

- id: `f-d28d79b5d7a9`, category `plugin_angular_or_deprecated`, current_state
- location: plugin_id=plugin-horey-angular
- likely causes: migrate the panels before upgrading: Grafana 12 no longer runs Angular plugins

### [minor] Plugin plugin-horey-angular is unsigned (unsigned)

- id: `f-6ff469c49d99`, category `plugin_unsigned`, current_state
- location: plugin_id=plugin-horey-angular
- likely causes: unsigned plugins may be refused after an upgrade
