"""
Fake products for the snapshot_api tests: "fake" and "fake_other" (an in-memory server of items, a provider implementing
horey.snapshot_contract, a create tool), and "broken" (its provider fails to import). Placeholders only.
"""

import dataclasses
from typing import Any

from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter
from horey.snapshot_api.config import TargetConfigurationError
from horey.snapshot_api.output import snapshot_output
from horey.snapshot_api.products import Product
from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import (Area, CompareOptionsBase, FindingCategory, FindingSettings, Identity, Phase, PreflightCheck, PreflightResult,
                                           ReportProfile, SnapshotOptionsBase, StorageSettings)
from horey.snapshot_contract.testing import FakeClock

# pylint: disable= missing-function-docstring

# The servers of the fake products: server name -> items; changed by the tests.
SERVERS: dict[str, dict[str, Any]] = {}
CLOCK = FakeClock()


class FakeItemsProvider:  # pylint: disable= too-many-public-methods
    """A provider over SERVERS[server]: one file per item; item_bad when a value is 30."""

    contract_version = CONTRACT_VERSION
    format_version = "1.0.0"
    finding_settings = FindingSettings(location_keys=("item",), location_id_keys=("item",))
    categories = {"item_changed": FindingCategory("major", "unknown", "Item {item} changed from {before} to {after}",
                                                  next_steps=("snapshot_api_get(snapshot_id={after_snapshot_id!r}, path={after_path!r})",)),
                  "item_bad": FindingCategory("critical", "current_state", "Item {item} is bad")}
    local_preflight = True

    def __init__(self, name: str, server: str = "server-horey") -> None:
        self.name = name
        self.server = server
        self.tool_label = f"horey.{name}"
        self.tool_version_key = f"horey_{name}_version"
        self.storage_settings = StorageSettings(name, f"HOREY_{name.upper()}_SNAPSHOTS_DIR", name, server_label=f"{name} server")
        self.report_profile = ReportProfile(title=name)

    @staticmethod
    def make_compare_options(**raw: Any) -> CompareOptionsBase:
        names = {field.name for field in dataclasses.fields(CompareOptionsBase)}
        return CompareOptionsBase(**{key: value for key, value in raw.items() if key in names})

    def compare_areas(self, ctx: Any) -> list[Area]:
        del ctx

        def area(run: Any) -> None:
            for name in sorted(set(run.before.files("items")) & set(run.after.files("items"))):
                old, new = run.before.read(f"items/{name}", {}), run.after.read(f"items/{name}", {})
                if old.get("value") != new.get("value"):
                    run.add(run.new_finding("item_changed", {"item": name}, before=old.get("value"), after=new.get("value"),
                                            evidence=run.evidence(f"items/{name}", f"items/{name}", "/value"),
                                            step_fields={"after_snapshot_id": run.after.id, "after_path": f"items/{name}"}))

        return [Area("items", area)]

    def compare_summary(self, view: Any) -> dict[str, Any]:
        return {f"{self.name}_version": (view.manifest.get(self.name) or {}).get("version")}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        for name in ctx.view.files("items"):
            if ctx.view.read(f"items/{name}", {}).get("value") == 30:
                ctx.add(ctx.new_finding("item_bad", {"item": name}))

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        del manifest
        return (1, 0, 0)

    @staticmethod
    def make_options(**raw: Any) -> SnapshotOptionsBase:
        return SnapshotOptionsBase.from_dict(raw)

    @staticmethod
    def error_classifier() -> Any:
        from horey.snapshot_contract.testing import _NoClassifier  # pylint: disable= import-outside-toplevel
        return _NoClassifier()

    def identity(self) -> Identity:
        return Identity.from_address(f"https://{self.server}.horey.com")

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> dict[str, Any]:
        del timeout, deadline, clock, budget
        return SERVERS.setdefault(self.server, {"item-horey-1": 10, "item-horey-2": 20, "item-horey-3": 30})

    def preflight_checks(self, options: Any) -> list[PreflightCheck]:
        del options
        return [PreflightCheck(f"{self.name}.connect", "access", "gate", "connect", lambda ctx: PreflightResult.passed({"version": "1.0.0"}), stage="gate")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        return report.to_dict()

    def manifest_fields(self, options: Any, baseline: Any, preflight: dict[str, Any]) -> dict[str, Any]:
        del options, baseline, preflight
        return {"product": self.name, self.name: {"version": "1.0.0"}, self.tool_version_key: "1.0.0"}

    @staticmethod
    def capture_phases(ctx: Any) -> list[Phase]:
        def items(run: Any) -> bool:
            for name, value in sorted(run.client.items()):
                if not run.file_item(f"items/{name}.json", "items", lambda value=value, name=name: {"name": name, "value": value}):
                    return False
            return True

        del ctx
        return [Phase("items", items)]

    @staticmethod
    def capture_progress(ctx: Any) -> None:
        ctx.manifest.setdefault("progress", {})["items"] = {"done": len(ctx.list_files("items")), "total": len(ctx.client), "errors": 0}

    @staticmethod
    def finish_capture(ctx: Any) -> None:
        ctx.manifest["counts"] = {"items": len(ctx.list_files("items"))}


class FakeProduct(Product):
    """The "fake" product: a target names the server in providers.items.server."""

    name = "fake"

    def load(self) -> Any:
        return FakeItemsProvider(self.name)

    def validate_target(self, target: Any) -> None:
        if not (target.providers.get("items") or {}).get("server"):
            raise TargetConfigurationError(f"Target configuration {target.file_name}: providers.items needs server")

    def make_provider(self, target: Any, resolver: Any) -> tuple[Any, str]:
        del resolver
        return FakeItemsProvider(self.name, target.providers["items"]["server"]), target.file_name

    def target_for_manifest(self, manifest: dict[str, Any], resolver: Any) -> str | None:
        return manifest.get("configuration_name")

    def register_tools(self, registry: Any, api: Any) -> None:
        product = self

        @registry.tool(name=f"{self.name}_create", read_only=False, destructive=True, idempotent=False)
        def create(label: str, baseline_snapshot_id: str = "", snapshot_id: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create a snapshot of a fake target (tests). Continue an incomplete one with next_call.
            """
            storage = api.storage(product)
            if snapshot_id and not configuration_name:
                configuration_name = storage.load_manifest(snapshot_id).get("configuration_name")
            target = api.target(configuration_name, product.name)
            provider, name = api.provider(target)
            snapshot = Snapshotter(provider, storage, configuration_name=name, clock=CLOCK).create(label, baseline_id=baseline_snapshot_id or None,
                                                                                                   snapshot_id=snapshot_id or None)
            return snapshot_output(snapshot, storage, product.name, name)


class FakeOtherProduct(FakeProduct):
    """A second fake product."""

    name = "fake_other"


class BrokenProduct(FakeProduct):
    """A product whose provider fails to import."""

    name = "broken"

    def load(self) -> Any:
        raise ImportError("No module named 'horey.broken_api'")

    def register_tools(self, registry: Any, api: Any) -> None:
        del registry, api


class OldContractProduct(FakeProduct):
    """A product written against another contract major version."""

    name = "old_contract"

    def load(self) -> Any:
        provider = FakeItemsProvider(self.name)
        provider.contract_version = "0.9.0"  # type: ignore[misc]
        return provider


CLASSES = {"fake": "fake_product:FakeProduct", "fake_other": "fake_product:FakeOtherProduct", "broken": "fake_product:BrokenProduct",
           "old_contract": "fake_product:OldContractProduct"}
