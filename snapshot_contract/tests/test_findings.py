"""
Testing horey.snapshot_contract.findings: the finding model (ids, serialization under the product's names) and the
catalog (conditions, overrides, titles, next steps, locations). Offline.
"""

import pytest

from horey.snapshot_contract.findings import Finding, FindingCatalog, occurrence_locations, plural, short_text
from horey.snapshot_contract.model import FindingCategory, FindingSettings, downgrade

# pylint: disable= missing-function-docstring

SETTINGS = FindingSettings(location_keys=("index", "index_title", "field"), location_id_keys=("index", "field"), url_key="product_horey_url",
                           urls_key="product_horey_urls", display_fields=lambda location: {"target": location.get("index_title") or location.get("index") or "?"},
                           location_sort_key=lambda location: (str(location.get("index") or ""),))
CATEGORIES = {
    "index_missing": FindingCategory("critical", "regression", "Index {target} is missing", "retention?", ("tool_horey_get(index={index!r})",),
                                     (("retention", None, "environment_change"), ("small", "minor", None))),
    "field_changed": FindingCategory("major", "unknown", "Field {field} of {target} changed from {before} to {after}", data=True),
}
CATALOG = FindingCatalog(CATEGORIES, SETTINGS)


@pytest.mark.unit
def test_catalog_conditions_overrides_and_locations() -> None:
    finding = CATALOG.new_finding("index_missing", {"index": "index_horey-1", "other": "dropped", "field": None})
    assert (finding.severity, finding.classification, finding.title) == ("critical", "regression", "Index index_horey-1 is missing")
    assert finding.location == {"index": "index_horey-1"} and finding.next_steps == ["tool_horey_get(index='index_horey-1')"]
    finding = CATALOG.new_finding("index_missing", {"index": "index_horey-1"}, {"retention", "small"})
    assert (finding.severity, finding.classification) == ("minor", "environment_change")
    finding = CATALOG.new_finding("index_missing", {}, severity="info")
    assert finding.severity == "info" and finding.title == "Index ? is missing" and not finding.next_steps, "a step needs all its fields"
    assert CATALOG.data_categories == {"field_changed"} and CATALOG.category_ids == ("index_missing", "field_changed")


@pytest.mark.unit
def test_finding_ids_and_serialization_use_the_settings() -> None:
    finding = CATALOG.new_finding("field_changed", {"index": "index_horey-1", "index_title": "Index Horey", "field": "field_horey"}, message="type",
                                  before="keyword", after="text", urls={"before": "https://horey.com/a", "after": "https://horey.com/b"})
    renamed = CATALOG.new_finding("field_changed", {"index": "index_horey-1", "index_title": "Renamed", "field": "field_horey"}, message="type")
    assert finding.compute_id() == renamed.compute_id(), "titles do not identify a finding"
    assert finding.title == "Field field_horey of Index Horey changed from keyword to text" and finding.url == "https://horey.com/b"
    full = finding.to_full()
    assert full["product_horey_url"] == "https://horey.com/b" and full["product_horey_urls"]["before"] == "https://horey.com/a"
    loaded = Finding.from_dict(full, SETTINGS)
    assert loaded.urls == finding.urls and loaded.id == finding.id and loaded.settings is SETTINGS
    compact = finding.to_compact()
    assert compact["product_horey_url"] == "https://horey.com/b" and "details" not in compact
    generic = Finding("category_horey", "info", "current_state", "title", {"b": 1, "a": 2})
    assert generic.compute_id().startswith("f-") and "url" in generic.to_full()


@pytest.mark.unit
def test_helpers() -> None:
    assert short_text("x" * 600)[-14:] == "...[truncated]" and short_text({"a": 1}) == '{"a": 1}' and short_text(3) == 3
    assert plural(1, "index") == "1 index" and plural(2, "panel") == "2 panels"
    assert downgrade("critical") == "major" and downgrade("info") == "info" and downgrade("unknown_horey") == "info"
    grouped = Finding("c", "info", "unknown", "t", {}, occurrences={"count": 2, "locations": [{"location": {"index": "a"}}, {"location": {"index": "b"}}]})
    assert occurrence_locations(grouped) == [{"index": "a"}, {"index": "b"}]
