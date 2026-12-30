"""
Testing horey.snapshot_contract.testing: the fakes behave as the engine's contexts (files, items, budget, guarded jobs,
findings from the provider's catalog) and the conformance tests pass for a minimal provider. Offline.
"""

import dataclasses
from typing import Any

import pytest

from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import (Area, CompareOptionsBase, FindingCategory, FindingSettings, Identity, Phase, PreflightCheck, PreflightResult,
                                           ReportProfile, SnapshotOptionsBase, StorageSettings)
from horey.snapshot_contract.testing import FakeCaptureContext, FakeCompareContext, FakeHealthContext, FakeSnapshotView
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests

# pylint: disable= missing-function-docstring


class MinimalProvider:
    """The smallest provider: one phase, one area, one category."""

    name = "minimal_horey"
    contract_version = CONTRACT_VERSION
    format_version = "1.0.0"
    tool_label = "horey.minimal_horey"
    tool_version_key = "horey_minimal_horey_version"
    storage_settings = StorageSettings("minimal_horey", "HOREY_MINIMAL_HOREY_SNAPSHOTS_DIR", "minimal_horey")
    finding_settings = FindingSettings(("item",), ("item",))
    categories = {"item_changed": FindingCategory("major", "unknown", "Item {item} changed", next_steps=("tool_horey_get(item={item!r}, at={anchor!r})",))}
    report_profile = ReportProfile(title="Minimal Horey")
    local_preflight = True

    @staticmethod
    def make_compare_options(**raw: Any) -> CompareOptionsBase:
        names = {field.name for field in dataclasses.fields(CompareOptionsBase)}
        return CompareOptionsBase(**{key: value for key, value in raw.items() if key in names})

    @staticmethod
    def compare_areas(ctx: Any) -> list[Area]:
        def area(run: Any) -> None:
            for name in sorted(set(run.before.files("items")) & set(run.after.files("items"))):
                if run.before.read(f"items/{name}") != run.after.read(f"items/{name}"):
                    run.add(run.new_finding("item_changed", {"item": name}))
        del ctx
        return [Area("items", area)]

    @staticmethod
    def compare_summary(view: Any) -> dict[str, Any]:
        return {"label": view.manifest.get("label")}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        del ctx

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        return (1, 0, 0) if manifest.get("version") else None

    @staticmethod
    def make_options(**raw: Any) -> SnapshotOptionsBase:
        return SnapshotOptionsBase.from_dict(raw)

    @staticmethod
    def error_classifier() -> Any:
        return None

    @staticmethod
    def identity() -> Identity:
        return Identity.from_address("https://minimal.horey.com")

    @staticmethod
    def configure_client(timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> Any:
        return {"timeout": timeout, "deadline": deadline, "clock": clock, "budget": budget}

    @staticmethod
    def preflight_checks(options: Any) -> list[PreflightCheck]:
        del options
        return [PreflightCheck("minimal.connect", "access", "gate", "connect", lambda ctx: PreflightResult.passed(), stage="gate")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        return report.to_dict()

    @staticmethod
    def manifest_fields(options: Any, baseline: Any, preflight: dict[str, Any]) -> dict[str, Any]:
        del options, baseline, preflight
        return {"product": "minimal_horey", "plan": {"items": None}}

    @staticmethod
    def capture_phases(ctx: Any) -> list[Phase]:
        del ctx
        return [Phase("items", lambda run: run.file_item("items/one.json", "items", lambda: {"value": 1}))]

    @staticmethod
    def capture_progress(ctx: Any) -> None:
        ctx.manifest["progress"]["items"] = {"done": len(ctx.list_files("items")), "total": 1, "errors": 0}

    @staticmethod
    def finish_capture(ctx: Any) -> None:
        ctx.manifest["counts"] = {"items": len(ctx.list_files("items"))}


class TestMinimalConformance(ProviderConformanceTests):
    """The conformance tests pass for the minimal provider."""

    pytestmark = pytest.mark.unit
    step_fields = {"anchor": "2026-12-20T02:05:00Z"}

    def make_provider(self) -> Any:
        return MinimalProvider()


@pytest.mark.unit
def test_capture_context_files_items_budget_and_guarded_jobs() -> None:
    ctx = FakeCaptureContext(SnapshotOptionsBase(), budget_items=2)
    assert ctx.file_item("items/a.json", "items", lambda: {"mail": "user-horey@horey.com"}) and "user-horey@horey.com" not in str(ctx.read("items/a.json"))
    assert ctx.file_item("items/b.json", "items", lambda: 1 / 0) and ctx.read("items/b.json")["capture_error"]["type"] == "ZeroDivisionError"
    assert not ctx.file_item("items/c.json", "items", lambda: 3), "the budget stops the third item"
    assert ctx.manifest["progress"]["items"] == {"done": 2, "total": 0, "errors": 1} and ctx.list_files("items") == ["a.json", "b.json"]
    ctx.guarded("items/d.json", "items", lambda: {}["missing"])()
    assert ctx.read("items/d.json")["error"]["type"] == "internal_error"
    ctx.abandon = True
    assert ctx.file_item("items/e.json", "items", lambda: 5) and ctx.read("items/e.json")["capture_error"]["type"] == "time_budget_exceeded"
    with ctx.slots(["key"], 2):
        ctx.write_text("report.md", "text")
    assert ctx.has("report.md") and ctx.write_gzip("rows.json.gz", {"rows": [1]}) > 0 and ctx.read("rows.json.gz") == {"rows": [1]}


@pytest.mark.unit
def test_compare_and_health_contexts_use_the_catalog() -> None:
    before = FakeSnapshotView("before-horey", {"snapshot_id": "before-horey"}, {"items/a.json": {"value": 1}, "items/b.json": {"value": 2}})
    after = FakeSnapshotView("after-horey", {"snapshot_id": "after-horey", "baseline_snapshot_id": "before-horey"}, {"items/a.json": {"value": 9},
                                                                                                                   "items/b.json": {"value": 2}})
    ctx = FakeCompareContext(MinimalProvider(), before, after)
    findings = ctx.run_areas()
    assert [(finding.category, finding.title) for finding in findings] == [("item_changed", "Item a.json changed")] and ctx.baseline_matches
    assert ctx.both_have("items/a.json") and not ctx.both_have("items/none.json") and ctx.mask("at 2026-12-20T02:00:00Z") == "at <time>"
    health = FakeHealthContext(MinimalProvider(), before)
    health.add(health.new_finding("item_changed", {"item": "x"}))
    assert health.findings[0].severity == "major" and before.files("items") == ["a.json", "b.json"]
