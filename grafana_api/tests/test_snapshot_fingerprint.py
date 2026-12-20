"""
Testing the snapshot fingerprints (frame statistics and hashes, raw rows and their caps), the masking of volatile values
in texts that are compared, and the sanitizing of everything written: no secrets, no email addresses. Offline.
"""

import math
from typing import Any

import pytest

from horey.grafana_api.snapshot_capture import normalize_alert_rule, normalize_panel, sanitize_datasource, summarize_plugin
from horey.grafana_api.snapshot_fingerprint import (canonical_json, cap_rows_bytes, drop_secret_keys, fingerprint_frame, frame_rows, is_logs_frame, mask_email,
                                                    mask_identity, mask_volatile, sanitize, sanitize_message, sanitize_url, series_key)

# pylint: disable= missing-function-docstring


def frame(fields: list[tuple[str, str, list[Any]]], name: str = "frame-horey", labels: dict[str, str] | None = None, meta: dict[str, Any] | None = None,
          entities: list[Any] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"name": name, "fields": [{"name": field, "type": field_type, **({"labels": labels} if labels and field_type == "number" else {})}
                                                       for field, field_type, _ in fields]}
    if meta:
        schema["meta"] = meta
    data: dict[str, Any] = {"values": [values for _, _, values in fields]}
    if entities is not None:
        data["entities"] = entities
    return {"schema": schema, "data": data}


@pytest.mark.unit
def test_fingerprint_frame() -> None:
    fingerprint = fingerprint_frame(frame([("Time", "time", [1000, 2000, 3000]), ("Value", "number", [1.5, None, 4.5]),
                                           ("host", "string", ["host-horey-1", "host-horey-2", "host-horey-1"])], labels={"host": "host-horey-1"},
                                          meta={"executedQueryString": "SELECT horey", "custom": {"ignored": True}}), "A")
    assert fingerprint["row_count"] == 3 and fingerprint["ref_id"] == "A" and fingerprint["meta"] == {"executedQueryString": "SELECT horey"}
    time_field, value_field, host_field = fingerprint["fields"]  # pylint: disable= unbalanced-tuple-unpacking
    assert time_field["stats"] == {"count": 3, "null_count": 0, "first": 1000, "last": 3000}
    assert value_field["labels"] == {"host": "host-horey-1"}
    assert value_field["stats"] == {"count": 2, "null_count": 1, "min": 1.5, "max": 4.5, "sum": 6.0, "avg": 3.0, "first": 1.5, "last": 4.5}
    assert host_field["stats"]["distinct"] == 2 and host_field["stats"]["count"] == 3
    assert len(fingerprint["schema_hash"]) == 16 and len(fingerprint["values_hash"]) == 32


@pytest.mark.unit
def test_values_hash_uses_12_significant_digits_and_exact_times() -> None:
    def values_hash(times: list[Any], values: list[Any]) -> str:
        return fingerprint_frame(frame([("Time", "time", times), ("Value", "number", values)]), "A")["values_hash"]

    reference = values_hash([1000, 2000], [1.0, 2.0])
    assert values_hash([1000, 2000], [1, 2]) == reference, "1 and 1.0 are equal"
    assert values_hash([1000, 2000], [1.0 + 1e-14, 2.0]) == reference, "beyond 12 significant digits"
    assert values_hash([1000, 2000], [1.000000001, 2.0]) != reference
    assert values_hash([1000, 2001], [1.0, 2.0]) != reference, "times are exact"
    assert values_hash([1000, 2000], [-0.0, 2.0]) == values_hash([1000, 2000], [0, 2.0])


@pytest.mark.unit
def test_fingerprint_special_values_and_logs() -> None:
    fingerprint = fingerprint_frame(frame([("Value", "number", [1.0, None, None])], entities=[{"NaN": [1], "Inf": [2]}]), "A")
    assert fingerprint["fields"][0]["stats"] == {"count": 1, "null_count": 0, "non_finite_count": 2, "min": 1.0, "max": 1.0, "sum": 1.0, "avg": 1.0,
                                                 "first": 1.0, "last": 1.0}
    logs = frame([("@message", "string", ["line-horey"])], meta={"preferredVisualisationType": "logs"})
    assert is_logs_frame(logs) and fingerprint_frame(logs, "A")["logs"] is True
    assert is_logs_frame(frame([("line", "string", ["a"])], meta={"type": "log-lines"}))
    assert not is_logs_frame(frame([("Value", "number", [1])]))


@pytest.mark.unit
def test_series_key() -> None:
    first = fingerprint_frame(frame([("Value", "number", [1])], name="cpu", labels={"host": "host-horey-1"}), "A")
    second = fingerprint_frame(frame([("Value", "number", [2])], name="cpu", labels={"host": "host-horey-1"}), "A")
    third = fingerprint_frame(frame([("Value", "number", [1])], name="cpu", labels={"host": "host-horey-2"}), "A")
    assert series_key(first) == series_key(second) != series_key(third)


@pytest.mark.unit
def test_frame_rows_keep_the_newest() -> None:
    ascending = frame([("Time", "time", [1, 2, 3, 4]), ("Value", "number", [10, 20, 30, math.nan])])
    rows = frame_rows(ascending, "A", 2)
    assert rows["columns"] == [[3, 4], [30, None]] and rows["truncated"] and rows["row_count"] == 4 and rows["rows_stored"] == 2
    descending = frame([("Time", "time", [4, 3, 2, 1]), ("Value", "number", [40, 30, 20, 10])])
    assert frame_rows(descending, "A", 2)["columns"] == [[4, 3], [40, 30]]
    frames = [frame_rows(ascending, "A", 10), frame_rows(descending, "B", 10)]
    assert cap_rows_bytes(frames, len(canonical_json(frames)) - 10) is True
    assert [item["rows_stored"] for item in frames] == [2, 2]
    assert frames[0]["columns"][0] == [3, 4] and frames[1]["columns"][0] == [4, 3], "the newest rows are kept"
    assert all(item["truncated"] for item in frames)
    tiny = [frame_rows(ascending, "A", 10)]
    assert cap_rows_bytes(tiny, 10) is True and tiny[0]["rows_stored"] == 0, "metadata alone exceeds: no rows"
    assert cap_rows_bytes([frame_rows(ascending, "A", 10)], 10 ** 6) is False


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [
    ("api error AccessDenied: RequestID: 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c, status 403", "api error AccessDenied: RequestID: <masked>, status 403"),
    ("api error AccessDenied: RequestID: 4f8a1b2c-3d4e-5f...", "api error AccessDenied: RequestID: <masked>"),
    ("operation failed, request id: 1a2b3c4d5e6f", "operation failed, request id: <masked>"),
    ("trace_id=0af7651916cd43dd8448eb211c80319c span_id=b7ad6b7169203331", "trace_id=<masked> span_id=<masked>"),
    ("dashboard 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c not found", "dashboard <uuid> not found"),
    ("cut uuid 4f8a1b2c-3d4e", "cut uuid <uuid>"),
    ("at 2026-12-20T02:00:00.123Z the query failed", "at <time> the query failed"),
    ("since 1766196300000", "since <epoch>"),
    ("query took 123ms", "query took <duration>"),
    ("context deadline exceeded after 30.001s", "context deadline exceeded after <duration>"),
    ("dial tcp 10.0.1.5:54321: connection refused", "dial tcp 10.0.1.5:<port>: connection refused"),
    ("object at 0xc000123abc", "object at <ptr>"),
    ("account 123456789012 is not authorized", "account 123456789012 is not authorized"),
])
def test_mask_volatile(text: str, expected: str) -> None:
    assert mask_volatile(text) == expected


@pytest.mark.unit
def test_mask_volatile_extra_patterns() -> None:
    assert mask_volatile("shard shard-horey-17 failed", [r"shard-horey-\d+"]) == "shard <masked> failed"


@pytest.mark.unit
def test_sanitize_urls_emails_and_messages() -> None:
    assert sanitize_url("https://user-horey:password-horey@grafana.horey.com/x?token=token-horey&var-key=v&page=2") == \
        "https://[redacted]@grafana.horey.com/x?token=[redacted]&var-key=v&page=2"
    assert sanitize_url("https://es.horey.com?api_key=key-horey&apikey=x&sig=s&from=1") == \
        "https://es.horey.com?api_key=[redacted]&apikey=[redacted]&sig=[redacted]&from=1"
    assert mask_email("User-Horey@horey.com") == mask_email("user-horey@horey.com"), "consistent"
    assert mask_email("user-horey@horey.com") != mask_email("user-horey-2@horey.com")
    assert mask_identity("admin-horey").startswith("user:") and mask_identity(None) is None
    value = sanitize({"text": "contact user-horey@horey.com", "list": ["https://user-horey:password-horey@db.horey.com"], "number": 1})
    assert value == {"text": f"contact {mask_email('user-horey@horey.com')}", "list": ["https://[redacted]@db.horey.com"], "number": 1}
    assert sanitize_message("host=db-horey user=user-horey password=password-horey sslmode=disable") == \
        "host=db-horey user=user-horey password=[redacted] sslmode=disable"
    assert sanitize_message("token: token-horey, secret=\"secret-horey\"") == "token: [redacted], secret=[redacted]"


@pytest.mark.unit
def test_drop_secret_keys_and_sanitize_datasource() -> None:
    assert drop_secret_keys({"timeInterval": "10s", "token": "token-horey", "nested": {"privateKey": "x", "keep": 1}, "httpHeaderName1": "X-Horey"}) == \
        {"timeInterval": "10s", "nested": {"keep": 1}, "httpHeaderName1": "X-Horey"}
    datasource = sanitize_datasource({"uid": "ds-horey", "name": "ds", "type": "influxdb", "url": "https://user-horey:password-horey@influx.horey.com",
                                      "basicAuthPassword": "password-horey", "password": "password-horey", "user": "user-horey",
                                      "jsonData": {"token": "token-horey", "httpMode": "GET"},
                                      "secureJsonData": {"password": "password-horey"}, "secureJsonFields": {"password": True, "basicAuthPassword": False}})
    assert datasource["url"] == "https://[redacted]@influx.horey.com"
    assert datasource["jsonData"] == {"httpMode": "GET"} and datasource["secureJsonFields"] == ["password"]
    assert "password-horey" not in str(datasource) and "token-horey" not in str(datasource)


@pytest.mark.unit
def test_normalize_panel_definition_hash_ignores_layout() -> None:
    panel = {"id": 2, "type": "timeseries", "title": "CPU", "gridPos": {"x": 0, "y": 0, "w": 12, "h": 8}, "targets": [{"refId": "A"}]}
    moved = {**panel, "gridPos": {"x": 12, "y": 8, "w": 12, "h": 8}}
    edited = {**panel, "title": "CPU usage"}
    assert normalize_panel(panel, "dashboard-horey")["definition_hash"] == normalize_panel(moved, "dashboard-horey")["definition_hash"]
    assert normalize_panel(panel, "dashboard-horey")["definition_hash"] != normalize_panel(edited, "dashboard-horey")["definition_hash"]
    assert normalize_panel(panel, "dashboard-horey")["has_queries"] is True
    assert normalize_panel({"id": 1, "type": "row", "panels": [{"id": 3}]}, "dashboard-horey")["model"]["panel_ids"] == [3]


@pytest.mark.unit
def test_normalize_alert_rule_same_shape_from_both_apis() -> None:
    provisioning = {"uid": "rule-horey", "title": "Rule Horey", "folderUID": "folder-horey", "ruleGroup": "group-horey", "condition": "B", "for": "5m",
                    "noDataState": "NoData", "execErrState": "Error", "isPaused": False, "labels": {"team": "horey"}, "annotations": {},
                    "notification_settings": {"receiver": "contact-point-horey"},
                    "data": [{"refId": "A", "datasourceUid": "ds-horey", "relativeTimeRange": {"from": 600, "to": 0},
                              "model": {"refId": "A", "query": "SELECT 1", "intervalMs": 1000, "maxDataPoints": 43200}},
                             {"refId": "B", "datasourceUid": "-100", "relativeTimeRange": {"from": 0, "to": 0},
                              "model": {"refId": "B", "type": "threshold", "expression": "A", "datasource": {"type": "__expr__", "uid": "-100"}}}]}
    k8s = {"metadata": {"name": "rule-horey", "annotations": {"grafana.app/folder": "folder-horey"},
                        "labels": {"grafana.app/folder": "folder-horey", "grafana.com/group": "group-horey", "grafana.com/group-index": "0"}},
           "spec": {"title": "Rule Horey", "trigger": {"interval": "1m"}, "for": "300s", "noDataState": "NoData", "execErrState": "Error",
                    "labels": {"team": "horey"}, "annotations": {}, "notificationSettings": {"type": "SimplifiedRouting", "receiver": "contact-point-horey"},
                    "expressions": {"B": {"source": True, "model": {"type": "threshold", "expression": "A"}},
                                    "A": {"datasourceUID": "ds-horey", "relativeTimeRange": {"from": "10m", "to": "0s"}, "model": {"query": "SELECT 1"}}}}}
    assert normalize_alert_rule(provisioning, "provisioning", 60)["normalized"] == normalize_alert_rule(k8s, "rules.alerting.grafana.app/v1beta1")["normalized"]


@pytest.mark.unit
def test_summarize_plugin() -> None:
    plugin = summarize_plugin({"id": "plugin-horey", "type": "panel", "name": "Horey", "signature": "unsigned", "enabled": True, "info": {"version": "1.0.0"},
                               "angularDetected": True, "dependencies": {"grafanaDependency": ">=10.0.0"}})
    assert plugin == {"id": "plugin-horey", "type": "panel", "name": "Horey", "version": "1.0.0", "signature": "unsigned", "signature_type": None,
                      "enabled": True, "core": False, "angular_detected": True, "deprecated": False, "state": None, "grafana_dependency": ">=10.0.0"}
