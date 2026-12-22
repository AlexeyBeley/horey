"""
Testing the snapshot engine's findings (grouping, ids, order, counts, verdict, filters) and reports (headlines,
comparison and health Markdown) with placeholder product categories and a placeholder report profile. Offline.
"""

import pytest

from horey.infrastructure_api.snapshot_engine.findings import count_findings, filter_findings, finalize_findings, verdict
from horey.infrastructure_api.snapshot_engine.report import comparison_report, headlines, health_report
from horey.snapshot_contract.findings import FindingCatalog
from horey.snapshot_contract.model import FindingCategory, FindingSettings, ReportProfile

# pylint: disable= missing-function-docstring

SETTINGS = FindingSettings(location_keys=("index", "field"), location_id_keys=("index", "field"), url_key="product_horey_url", urls_key="product_horey_urls",
                           location_sort_key=lambda location: (str(location.get("index") or ""),))
CATALOG = FindingCatalog({
    "index_missing": FindingCategory("critical", "regression", "Index {index} is missing"),
    "field_changed": FindingCategory("major", "unknown", "Field {field} of {index} changed"),
    "plugin_added": FindingCategory("info", "expected_upgrade_change", "Plugin {field} was added"),
    "version_changed": FindingCategory("info", "expected_upgrade_change", "Product Horey changed from {before} to {after}"),
    "old_index": FindingCategory("minor", "current_state", "Index {index} is old"),
}, SETTINGS)
PROFILE = ReportProfile(title="Product Horey", upgrade_risk_categories=("old_index",), always_headline_categories=("version_changed",),
                        headline=lambda finding: "Indices missing" if finding.category == "index_missing" else None, link_text="open in Product Horey",
                        occurrence_keys=("index",))


def findings() -> list:
    return [CATALOG.new_finding("field_changed", {"index": f"index_horey-{index}", "field": "field_horey"}, message="type changed",
                                urls={"after": f"https://horey.com/{index}"}) for index in (2, 1)] + [
        CATALOG.new_finding("index_missing", {"index": "index_horey-3"}), CATALOG.new_finding("plugin_added", {"field": "plugin_horey"}),
        CATALOG.new_finding("version_changed", {}, before="3.7.0", after="3.9.0")]


@pytest.mark.unit
def test_grouping_order_counts_and_verdict() -> None:
    final = finalize_findings(findings())
    assert [finding.category for finding in final] == ["index_missing", "field_changed", "plugin_added", "version_changed"]
    grouped = final[1]
    assert grouped.occurrences["count"] == 2 and grouped.title.endswith("(and 1 more)") and grouped.location == {"field": "field_horey"}
    assert [item["location"]["index"] for item in grouped.occurrences["locations"]] == ["index_horey-1", "index_horey-2"], "location order"
    assert grouped.occurrences["locations"][0]["product_horey_url"] == "https://horey.com/1"
    assert all(finding.id.startswith("f-") for finding in final) and final == finalize_findings(findings()), "deterministic"
    assert count_findings(final)["by_severity"] == {"critical": 1, "major": 1, "minor": 0, "info": 2}
    assert verdict(final, False) == "FAIL" and verdict(final[1:], False) == "WARN" and verdict(final[2:], False) == "PASS" and verdict(final[2:], True) == "WARN"


@pytest.mark.unit
def test_filters() -> None:
    final = finalize_findings(findings())
    assert [finding.category for finding in filter_findings(final, "major")] == ["index_missing", "field_changed"]
    assert [finding.category for finding in filter_findings(final, location_filter={"index": "index_horey-2"})] == ["field_changed"], "occurrences match"
    assert filter_findings(final, classifications=["regression"], categories=["index_missing"], category_ids=CATALOG.category_ids)[0].category == "index_missing"
    with pytest.raises(ValueError, match="Unknown categories"):
        filter_findings(final, categories=["unknown_horey"], category_ids=CATALOG.category_ids)
    with pytest.raises(ValueError, match="min_severity"):
        filter_findings(final, "fatal")


@pytest.mark.unit
def test_reports_use_the_profile() -> None:
    final = finalize_findings(findings())
    assert headlines(final, PROFILE) == ["Indices missing", "Field field_horey of index_horey-1 changed (and 1 more)", "Product Horey changed from 3.7.0 to 3.9.0"]
    summary = {"verdict": "FAIL", "headlines": headlines(final, PROFILE), "counts": count_findings(final), "partial": False,
               "inputs": {"before": {"snapshot_id": "before-horey", "created": "2026-12-20T03:07:00Z"}, "after": {"snapshot_id": "after-horey"}},
               "warnings": ["warning horey"], "parameters": {"mask": True}}
    report = comparison_report(summary, final, PROFILE)
    assert report.startswith("# Product Horey snapshot comparison: FAIL\n\nBefore: `before-horey` (2026-12-20T03:07:00Z).")
    assert "## Regressions" in report and "## Unexplained differences" in report and "## Warnings\n\n- warning horey" in report
    assert "  - index=index_horey-1 ([link](https://horey.com/1))" in report
    health = health_report({"snapshot_id": "snapshot-horey", "label": "label-horey", "anchor": "2026-12-20T02:05:00Z", "status": "complete",
                            "counts": {"indices": 3}}, finalize_findings([CATALOG.new_finding("old_index", {"index": "index_horey-1"})]), PROFILE)
    assert health.startswith("# Product Horey snapshot health: snapshot-horey\n\nLabel `label-horey`, anchor 2026-12-20T02:05:00Z, status complete.")
    assert "## Problems that exist now\n\nNone." in health and "## Upgrade risks\n\n### [minor] Index index_horey-1 is old" in health
