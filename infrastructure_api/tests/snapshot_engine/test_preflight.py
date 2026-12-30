"""
Testing the snapshot engine's preflight with fake checks and the fake product: a failed gate is reported alone, every
failure is listed, lane pools are never exceeded, the order is deterministic, check and total timeouts, not_available
and warning do not block, nothing is written and retention is untouched on failure, regression candidates against the
baseline's report, no secret in the report, the local lane. Offline.
"""

import datetime
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fake_provider import NOW, FakeClock, FakeOptions, FakeProvider, FakeServer

from horey.infrastructure_api.snapshot_engine.preflight import PreflightError, PreflightRun, PreflightRunner, run_preflight
from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage
from horey.snapshot_contract.model import PreflightCheck, PreflightResult

# pylint: disable= missing-function-docstring


def check(check_id: str, outcome: str = "passed", lane: str = "rest", stage: str = "lanes", sleep: float = 0.0, required: bool = True,  # pylint: disable= too-many-arguments, too-many-positional-arguments
          message: str = "", data: dict[str, Any] | None = None, counter: dict[str, Any] | None = None) -> PreflightCheck:
    def run(ctx: PreflightRun) -> PreflightResult:
        del ctx
        if counter is not None:
            with counter["lock"]:
                counter["in_flight"][lane] = counter["in_flight"].get(lane, 0) + 1
                counter["peak"][lane] = max(counter["peak"].get(lane, 0), counter["in_flight"][lane])
        try:
            time.sleep(sleep)
        finally:
            if counter is not None:
                with counter["lock"]:
                    counter["in_flight"][lane] -= 1
        return PreflightResult(outcome, message or f"{check_id} {outcome}", data=dict(data or {}))

    return PreflightCheck(check_id, area="area-horey", lane=lane, title=f"Check {check_id}", run=run, required=required, stage=stage,
                          permission=f"permission-{check_id}", fix=f"fix {check_id}")


def ids(report: Any, outcome: str) -> list[str]:
    return [item["id"] for item in report.to_dict()["checks"] if item["outcome"] == outcome]


@pytest.mark.unit
def test_a_failed_gate_is_reported_alone() -> None:
    checks = [check("gate.connect", "failed", lane="gate", stage="gate"), check("gate.version", lane="gate", stage="gate"), check("rest.a"), check("aws.b", lane="aws")]
    with pytest.raises(PreflightError, match="^gate.connect failed$") as error_info:
        run_preflight(checks, None, FakeClock())
    report = error_info.value.report
    assert report.gate_failed and ids(report, "failed") == ["gate.connect"] and ids(report, "not_run") == ["gate.version", "rest.a", "aws.b"]
    assert report.to_dict()["counts"]["not_run"] == 3


@pytest.mark.unit
def test_every_failure_is_listed_in_declared_order_and_non_blocking_outcomes() -> None:
    checks = [check("gate.connect", lane="gate", stage="gate"), check("rest.slow", "failed", sleep=0.05), check("rest.fast", "failed"),
              check("rest.missing", "not_available"), check("aws.metric", "warning", lane="aws"), check("aws.optional", "failed", lane="aws", required=False),
              check("aws.ok", lane="aws")]
    with pytest.raises(PreflightError) as error_info:
        run_preflight(checks, None, FakeClock())
    report = error_info.value.report
    assert [item["id"] for item in report.to_dict()["checks"]] == [item.id for item in checks], "declared order"
    assert [item.id for item in report.failures] == ["rest.slow", "rest.fast"] and report.status == "preflight_failed"
    assert str(error_info.value).startswith("2 preflight checks failed:\n- [rest.slow] rest.slow failed Fix: fix rest.slow")
    document = report.to_dict()
    assert document["counts"] == {"passed": 2, "failed": 3, "not_available": 1, "warning": 1}
    failed = next(item for item in document["checks"] if item["id"] == "rest.fast")
    assert failed["fix"] == "fix rest.fast" and failed["permission"] == "permission-rest.fast"
    assert run_preflight(checks[:1] + checks[3:5], None, FakeClock()).status == "passed", "not_available and warning do not block"


@pytest.mark.unit
def test_lane_pools_are_never_exceeded_and_lanes_run_in_parallel() -> None:
    counter: dict[str, Any] = {"lock": threading.Lock(), "in_flight": {}, "peak": {}}
    checks = [check(f"rest.{index}", sleep=0.05, counter=counter) for index in range(6)]
    checks += [check(f"aws.{index}", lane="aws", sleep=0.05, counter=counter) for index in range(6)]
    started = time.monotonic()
    report = run_preflight(checks, None, FakeClock(), runner=PreflightRunner(lane_pools={"rest": 2, "aws": 3}))
    assert report.status == "passed" and counter["peak"] == {"rest": 2, "aws": 3}
    assert time.monotonic() - started < 0.05 * 6, "the lanes run in parallel"


@pytest.mark.unit
def test_check_and_total_timeouts() -> None:
    checks = [check("rest.hangs", sleep=0.5), check("rest.quick")]
    report = run_preflight(checks, None, FakeClock(), runner=PreflightRunner(check_timeout=0.1, total_timeout=5), raise_on_failure=False)
    assert ids(report, "failed") == ["rest.hangs"] and "timed out after 0.1 s" in report.results["rest.hangs"].message
    checks = [check(f"rest.{index}", sleep=0.3) for index in range(4)]
    report = run_preflight(checks, None, FakeClock(), runner=PreflightRunner(check_timeout=5, total_timeout=0.4, lane_pools={"rest": 1}),
                           raise_on_failure=False)
    messages = [report.results[item.id].message for item in checks]
    assert any("not run within the preflight's 0.4 s" in message for message in messages)
    assert report.status == "preflight_failed"


@pytest.mark.unit
def test_lanes_see_the_gate_results_and_no_secret_in_the_report() -> None:
    seen = {}

    def lane_check(ctx: PreflightRun) -> PreflightResult:
        seen["gate"] = ctx.results["gate.connect"].data
        return PreflightResult.failed("GET https://user-horey:password-horey@search.horey.com/_cat?token=token-horey failed for user-horey@horey.com")

    checks = [check("gate.connect", lane="gate", stage="gate", data={"version": "3.9.0", "user": "user-horey"}),
              PreflightCheck("rest.secret", "area-horey", "rest", "Check secret", lane_check)]
    report = run_preflight(checks, None, FakeClock(), raise_on_failure=False)
    text = str(report.to_dict())
    assert seen["gate"]["version"] == "3.9.0" and "password-horey" not in text and "token-horey" not in text and "user-horey@horey.com" not in text
    assert report.identity["user"].startswith("user:") and "user-horey" not in str(report.identity)


@pytest.mark.unit
def test_regression_candidates_against_the_baseline_report() -> None:
    baseline = {"preflight": {"checks": [{"id": "rest.security", "outcome": "passed"}, {"id": "rest.alerting", "outcome": "failed"}]}}
    with pytest.raises(PreflightError) as error_info:
        run_preflight([check("rest.security", "failed"), check("rest.alerting", "failed")], None, FakeClock(), baseline)
    report = error_info.value.report
    assert report.regression_candidates == {"rest.security"}
    document = next(item for item in report.to_dict()["checks"] if item["id"] == "rest.security")
    assert document["regression_candidate"] and document["next_steps"]
    assert "(passed in the baseline: regression candidate)" in str(error_info.value)


@pytest.mark.unit
def test_a_failed_preflight_writes_nothing_and_leaves_retention(tmp_path: Path) -> None:
    clock = FakeClock()
    server = FakeServer(clock)
    storage = SnapshotStorage(FakeProvider.storage_settings, tmp_path / "snapshots")
    snapshotter = Snapshotter(FakeProvider(server), storage, clock=clock)
    kept = [snapshotter.create(f"kept-{index}").id for index in range(3)]
    server.preflight_failures = {"fake.items": "403 on items"}
    with pytest.raises(PreflightError, match="403 on items"):
        snapshotter.create("after")
    assert [item["snapshot_id"] for item in storage.list()] == kept, "nothing created, nothing deleted"
    report = snapshotter.check_preflight(FakeOptions())
    assert report.status == "preflight_failed" and report.results["local.retention"].data["would_delete"] == kept[0]


@pytest.mark.unit
def test_local_lane(tmp_path: Path) -> None:
    clock = FakeClock()
    server = FakeServer(clock)
    storage = SnapshotStorage(FakeProvider.storage_settings, tmp_path / "snapshots")
    snapshotter = Snapshotter(FakeProvider(server), storage, clock=clock)
    snapshot = snapshotter.create("before")
    assert storage.read_json(snapshot.id, "preflight.json")["status"] == "passed" and "preflight.json" in snapshot.manifest["files"]
    report = snapshotter.check_preflight(FakeOptions(), storage.load_manifest(snapshot.id))
    assert report.status == "passed" and report.results["local.clock_skew"].outcome == "not_available"
    other = {**storage.load_manifest(snapshot.id), "server_key": "https://other.horey.com:443", "format_version": "2.0.0", "product": "other_horey"}
    report = snapshotter.check_preflight(FakeOptions(), other)
    message = report.results["local.baseline"].message
    assert "another server" in message and "is a other_horey snapshot" in message and "format 2.0.0" in message
    assert snapshotter.check_preflight(FakeOptions(concurrency=0)).results["local.options"].outcome == "failed"

    def skewed(ctx: PreflightRun) -> PreflightResult:
        del ctx
        return PreflightResult.passed({"server_time": (NOW + datetime.timedelta(minutes=5)).isoformat()})

    server_check = PreflightCheck("fake.time", "access", "gate", "server time", skewed, stage="gate")
    snapshotter.provider.preflight_checks = lambda options: [server_check]  # type: ignore[method-assign]
    report = snapshotter.check_preflight(FakeOptions())
    assert report.results["local.clock_skew"].outcome == "failed" and "300 s off" in report.results["local.clock_skew"].message
