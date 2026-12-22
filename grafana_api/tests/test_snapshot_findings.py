"""
Testing the Grafana finding categories after the move of the finding model to the snapshot contract: for every category
the finding id equals the one horey.grafana_api 1.1.0 computed (category, identifying location keys, masked message),
titles and next steps format, the data flag matches DATA_CATEGORIES, and the grafana_url / grafana_urls names. Offline.
"""

import pytest

from horey.grafana_api.snapshot_findings import CATEGORIES, DATA_CATEGORIES, GRAFANA_FINDING_SETTINGS, Finding, new_finding
from horey.snapshot_contract.hashing import json_sha256

# pylint: disable= missing-function-docstring

# horey.grafana_api 1.1.0: the keys that identified a finding.
LEGACY_LOCATION_ID_KEYS = ("dashboard_uid", "panel_id", "ref_id", "variable", "datasource_uid", "alert_rule_uid", "plugin_id",
                           "contact_point", "folder_uid", "library_panel_uid", "item")
LOCATION = {"dashboard_uid": "dashboard-horey", "dashboard_title": "Dashboard Horey", "folder_title": "Folder Horey", "panel_id": 7,
            "panel_title": "Panel Horey", "ref_id": "A", "variable": "variable_horey", "datasource_uid": "ds-horey", "datasource_name": "ds horey",
            "datasource_type": "influxdb", "alert_rule_uid": "rule-horey", "alert_rule_title": "Rule Horey", "plugin_id": "plugin-horey",
            "contact_point": "contact-point-horey", "folder_uid": "folder-horey", "library_panel_uid": "library-horey", "item": "item-horey"}
STEP_FIELDS = {"time_from": "1766196300000", "time_to": "1766217900000", "variables": "{}", "max_data_points": 1000, "interval_ms": 60000,
               "after_evidence": "dashboards/dashboard-horey/data/7.json", "after_snapshot_id": "20261220T030700Z-after-000002",
               "after_path": "dashboards/dashboard-horey/data/7.json", "anchor": "2026-12-20T02:05:00Z"}


def legacy_id(category: str, location: dict, message: str) -> str:
    return "f-" + json_sha256([category, {name: location[name] for name in LEGACY_LOCATION_ID_KEYS if location.get(name) is not None}, message])[:12]


@pytest.mark.unit
@pytest.mark.parametrize("category", sorted(CATEGORIES))
def test_every_category_keeps_its_finding_id(category: str) -> None:
    finding = new_finding(category, dict(LOCATION), message="message horey", before="before horey", after="after horey", step_fields=STEP_FIELDS,
                          urls={"after": "https://grafana.horey.com/d/dashboard-horey"})
    assert finding.compute_id() == legacy_id(category, LOCATION, "message horey")
    assert "?" not in finding.title or "{" not in CATEGORIES[category].title
    assert len(finding.next_steps) == len(CATEGORIES[category].next_steps), "every step formats with full fields"
    assert CATEGORIES[category].data == (category in DATA_CATEGORIES)
    full = finding.to_full()
    assert full["grafana_url"] == "https://grafana.horey.com/d/dashboard-horey" and full["grafana_urls"] == {"after": "https://grafana.horey.com/d/dashboard-horey"}
    assert "urls" not in full and Finding.from_dict(full, GRAFANA_FINDING_SETTINGS).urls == finding.urls
