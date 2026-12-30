"""
A fake product for the snapshot engine tests: an in-memory server of items, a provider implementing the
horey.snapshot_contract protocols over it, and a fake clock. Every request costs seconds_per_request of the fake clock,
so budgets stop calls deterministically. Placeholders only.
"""

import dataclasses
import datetime
import threading
from typing import Any

from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.model import (Area, BudgetStop, CompareOptionsBase, FindingCategory, FindingSettings, Identity, Phase, PreflightCheck, PreflightResult, ReportProfile,
                                           SnapshotOptionsBase, StorageSettings)
from horey.snapshot_contract.paths import safe_name

# pylint: disable= missing-function-docstring

NOW = datetime.datetime(2026, 12, 20, 3, 7, 0, tzinfo=datetime.timezone.utc)
SETTINGS = StorageSettings(product="product_horey", environment_variable="HOREY_PRODUCT_HOREY_SNAPSHOTS_DIR", version_block="product_horey",
                           server_label="Product Horey server")


class FakeClock:
    """
    A fixed now; a monotonic clock that advances only when told (requests, sleeps).
    """

    def __init__(self) -> None:
        self.current = 1000.0
        self.wall = NOW
        self.lock = threading.Lock()

    def monotonic(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        with self.lock:
            self.current += seconds

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)

    def now(self) -> datetime.datetime:
        return self.wall


class FakeDeadlineError(Exception):
    """The client stopped before the call's deadline."""


class FakeRetryableError(Exception):
    """A 503."""


class FakeServer:
    """
    The product: items and their values; failures injected per item.
    """

    def __init__(self, clock: FakeClock, items: int = 12) -> None:
        self.clock = clock
        self.version = "3.7.0"
        self.items = {f"item-horey-{index:02d}": index * 10 for index in range(items)}
        self.seconds_per_request = 0.0
        self.failures: dict[str, list[Exception]] = {}
        self.preflight_failures: dict[str, str] = {}
        self.requests: list[str] = []
        self.lock = threading.Lock()

    def get(self, name: str, deadline: float | None) -> Any:
        if deadline is not None and self.clock.monotonic() + self.seconds_per_request > deadline:
            raise FakeDeadlineError(name)
        with self.lock:
            self.requests.append(name)
            failures = self.failures.get(name) or []
            failure = failures.pop(0) if failures else None
        self.clock.advance(self.seconds_per_request)
        if failure is not None:
            raise failure
        return self.items[name] if name != "list" else sorted(self.items)


class FakeClient:
    """
    One run's client: the server, the deadline.
    """

    def __init__(self, server: FakeServer, deadline: float | None) -> None:
        self.server = server
        self.deadline = deadline

    def get(self, name: str) -> Any:
        return self.server.get(name, self.deadline)


class FakeClassifier:
    """
    FakeDeadlineError stops, FakeRetryableError is retried.
    """

    @staticmethod
    def is_budget_stop(error: BaseException) -> bool:
        return isinstance(error, FakeDeadlineError)

    @staticmethod
    def unwrap(error: BaseException) -> BaseException:
        return error

    @staticmethod
    def is_retryable(error: BaseException) -> bool:
        return isinstance(error, FakeRetryableError)

    @staticmethod
    def describe(error: BaseException) -> dict[str, Any]:
        return {"type": type(error).__name__, "message": str(error), "message_masked": str(error)}


@dataclasses.dataclass
class FakeOptions(SnapshotOptionsBase):
    """The product's options: the slot ceiling per item group."""

    slot_ceiling: int = 2


CATEGORIES = {"item_bad": FindingCategory("major", "current_state", "Item {item} has the bad value {after}"),
              "item_changed": FindingCategory("major", "unknown", "Item {item} changed from {before} to {after}")}
FINDING_SETTINGS = FindingSettings(location_keys=("item",), location_id_keys=("item",), url_key="product_horey_url", urls_key="product_horey_urls")


class FakeProvider:  # pylint: disable= too-many-public-methods
    """
    The provider of the fake product: phases "list", "items" (one file per item, resumable) and "summary".
    """

    name = "product_horey"
    contract_version = CONTRACT_VERSION
    format_version = "1.0.0"
    tool_label = "horey.product_horey"
    tool_version_key = "horey_product_horey_version"
    storage_settings = SETTINGS
    finding_settings = FINDING_SETTINGS
    categories = CATEGORIES
    report_profile = ReportProfile(title="Product Horey")
    local_preflight = True

    def __init__(self, server: FakeServer, address: str = "https://product.horey.com") -> None:
        self.server = server
        self.address = address

    def identity(self) -> Identity:
        return Identity.from_address(self.address)

    @staticmethod
    def make_options(**raw: Any) -> FakeOptions:
        return FakeOptions.from_dict(raw)  # type: ignore[return-value]

    @staticmethod
    def error_classifier() -> FakeClassifier:
        return FakeClassifier()

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> FakeClient:
        del timeout, clock, budget
        return FakeClient(self.server, deadline)

    def preflight_checks(self, options: Any) -> list[PreflightCheck]:
        del options

        def check(check_id: str) -> PreflightCheck:
            def run(ctx: Any) -> PreflightResult:
                del ctx
                message = self.server.preflight_failures.get(check_id)
                return PreflightResult.failed(message) if message else PreflightResult.passed({"version": self.server.version})
            return PreflightCheck(check_id, area="access", lane="fake", title=f"check {check_id}", run=run, fix=f"fix {check_id}")

        return [check("fake.connect"), check("fake.items")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        return {"status": report.status, "version": report.results["fake.connect"].data.get("version")}

    def manifest_fields(self, options: Any, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        del options, baseline
        return {"product": self.name, "product_horey": {"version": preflight.get("version")}, "horey_product_horey_version": "1.0.0",
                "plan": {"items": None}}

    def capture_phases(self, ctx: Any) -> list[Phase]:
        client: FakeClient = ctx.client

        def phase_list(run: Any) -> bool:
            if run.manifest["plan"].get("items") is not None:
                return True
            if not run.can_start():
                return False
            items, info = run.attempt("list", lambda: client.get("list"))
            run.manifest["plan"]["items"] = items if "error" not in info else []
            run.save()
            return True

        def phase_items(run: Any) -> bool:
            def job(name: str) -> Any:
                def capture() -> None:
                    if run.abandoned:
                        run.write(f"items/{safe_name(name)}.json", {"name": name, "capture_error": run.abandon_error()})
                        run.item_done("items", error=True)
                        return
                    with run.slots([f"{self.identity().server_key}#group"], run.options.slot_ceiling):
                        value, info = run.attempt(f"item:{name}", lambda: client.get(name))
                    document = {"name": name, "value": value} if "error" not in info else {"name": name, "capture_error": info["error"]}
                    run.write(f"items/{safe_name(name)}.json", document)
                    run.item_done("items", error="error" in info)
                return capture

            return run.run_jobs(run.guarded(f"items/{safe_name(name)}.json", "items", job(name))
                                for name in run.manifest["plan"]["items"] or [] if not run.has(f"items/{safe_name(name)}.json"))

        def phase_summary(run: Any) -> bool:
            return run.file_item("summary/items.json", "summary", lambda: {"count": len(run.manifest["plan"]["items"] or [])})

        return [Phase("list", phase_list), Phase("items", phase_items), Phase("summary", phase_summary)]

    @staticmethod
    def capture_progress(ctx: Any) -> None:
        items = ctx.manifest.get("plan", {}).get("items") or []
        ctx.manifest.setdefault("progress", {})["items"] = {"done": len(ctx.list_files("items")), "total": len(items), "errors": 0}

    @staticmethod
    def finish_capture(ctx: Any) -> None:
        errors = sum(1 for name in ctx.list_files("items") if ctx.read(f"items/{name}", {}).get("capture_error"))
        ctx.manifest["counts"] = {"items": len(ctx.list_files("items"))}
        ctx.manifest["errors"] = {"capture_error": errors} if errors else {}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        for name in ctx.view.files("items"):
            document = ctx.view.read(f"items/{name}", {})
            if document.get("value") == 30:
                ctx.add(ctx.new_finding("item_bad", {"item": document["name"]}, after=document["value"]))

    @staticmethod
    def make_compare_options(**raw: Any) -> CompareOptionsBase:
        names = {field.name for field in dataclasses.fields(CompareOptionsBase)}
        return CompareOptionsBase(**{key: value for key, value in raw.items() if key in names})

    @staticmethod
    def compare_areas(ctx: Any) -> list[Area]:
        del ctx

        def compare_items(run: Any) -> None:
            for name in sorted(set(run.before.files("items")) | set(run.after.files("items"))):
                path = f"items/{name}"
                before, after = run.before.read(path, {}), run.after.read(path, {})
                if before.get("value") != after.get("value") and run.both_have(path):
                    run.add(run.new_finding("item_changed", {"item": before.get("name") or after.get("name")}, before=before.get("value"),
                                            after=after.get("value"), message=run.mask("value changed at 2026-12-20T02:00:00Z"),
                                            evidence=run.evidence(path, path, "/value"), path=f"items/{name}"))

        return [Area("items", compare_items)]

    @staticmethod
    def compare_summary(view: Any) -> dict[str, Any]:
        return {"product_horey_version": (view.manifest.get("product_horey") or {}).get("version")}

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        version = (manifest.get("product_horey") or {}).get("version")
        return tuple(int(part) for part in version.split(".")) if version else None  # type: ignore[return-value]


__all__ = ["BudgetStop", "FakeClock", "FakeServer", "FakeProvider", "FakeOptions", "FakeRetryableError", "FakeDeadlineError", "NOW", "SETTINGS"]
