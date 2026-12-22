"""
The preflight: before a snapshot writes anything, the checks prove access to everything the capture reads. Any failed
required check fails the create (PreflightError, status "preflight_failed") and nothing is created: no directory, no
retention slot used, no snapshot deleted. Every failed check is listed, not only the first.

Stages:
 1. gate: the provider's gate checks, one at a time in the calling thread (each enforces its own request timeouts); a
    failed gate is reported alone and nothing else runs.
 2. lanes: every other check, in parallel per lane, each lane with its own pool (e.g. the REST lane at most 2 requests in
    flight), a timeout per check and a total timeout.

Outcomes: passed; failed (blocking when required); not_available (an unknown route or plugin: recorded, not blocking);
warning (not blocking). The report lists the checks in their declared order, whatever the completion order.

The engine's local lane (providers with local_preflight): the storage is writable and has room, no incomplete snapshot of
the server, the retention preview, the baseline is complete and of the same server, product and format, the options
are valid, the clock agrees with the server's.
"""

import concurrent.futures
import dataclasses
import shutil
import time
from typing import Any, Callable, Sequence

from horey.snapshot_contract.model import (PREFLIGHT_FAILED, PREFLIGHT_NOT_AVAILABLE, PREFLIGHT_OUTCOMES, PREFLIGHT_PASSED, PREFLIGHT_WARNING, PreflightCheck,
                                           PreflightResult, SnapshotError)
from horey.snapshot_contract.sanitize import mask_identity, sanitize_message
from horey.snapshot_contract.timeutil import parse_iso, utc_now_iso

STAGE_GATE, STAGE_LANES = "gate", "lanes"
LANE_LOCAL = "local"
DEFAULT_CHECK_TIMEOUT_SECONDS = 10.0
DEFAULT_TOTAL_TIMEOUT_SECONDS = 30.0
# Requests in flight per lane; other lanes get DEFAULT_LANE_POOL.
DEFAULT_LANE_POOLS = {"rest": 2, "aws": 4, LANE_LOCAL: 2}
DEFAULT_LANE_POOL = 2
MIN_FREE_BYTES = 100 * 1024 * 1024
MAX_CLOCK_SKEW_SECONDS = 60


@dataclasses.dataclass
class PreflightRun:
    """
    One preflight (horey.snapshot_contract's PreflightContext): the options, the clock, the baseline manifest and the
    results so far (the gate's, for the lanes).
    """

    options: Any
    clock: Any
    baseline: dict[str, Any] | None
    results: dict[str, PreflightResult] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class PreflightReport:
    """
    The outcome of every check, in declared order.
    """

    checks: list[PreflightCheck]
    results: dict[str, PreflightResult]
    duration_ms: int = 0
    identity: dict[str, Any] = dataclasses.field(default_factory=dict)
    gate_failed: bool = False
    regression_candidates: set[str] = dataclasses.field(default_factory=set)
    checked: str = dataclasses.field(default_factory=utc_now_iso)

    @property
    def failures(self) -> list[PreflightCheck]:
        """
        The required checks that failed.

        :return:
        """

        return [check for check in self.checks if check.required and check.id in self.results and self.results[check.id].outcome == PREFLIGHT_FAILED]

    @property
    def status(self) -> str:
        """
        "passed" or "preflight_failed".

        :return:
        """

        return "preflight_failed" if self.failures else "passed"

    def counts(self) -> dict[str, int]:
        """
        Checks per outcome, plus not run (after a failed gate).

        :return:
        """

        counts = {outcome: 0 for outcome in PREFLIGHT_OUTCOMES}
        for check in self.checks:
            result = self.results.get(check.id)
            if result is None:
                counts["not_run"] = counts.get("not_run", 0) + 1
            else:
                counts[result.outcome] = counts.get(result.outcome, 0) + 1
        return counts

    def check_document(self, check: PreflightCheck) -> dict[str, Any]:
        """
        One check of the report.

        :param check:
        :return:
        """

        result = self.results.get(check.id)
        document: dict[str, Any] = {"id": check.id, "area": check.area, "lane": check.lane, "stage": check.stage, "title": check.title,
                                    "required": check.required, "outcome": result.outcome if result else "not_run"}
        if result is not None:
            document.update({"message": sanitize_message(result.message), "duration_ms": result.duration_ms})
            if result.status_code is not None:
                document["status_code"] = result.status_code
            if result.request:
                document["request"] = sanitize_message(result.request)
        if check.permission:
            document["permission"] = check.permission
        if result is not None and result.outcome == PREFLIGHT_FAILED and check.fix:
            document["fix"] = check.fix
        if check.id in self.regression_candidates:
            document["regression_candidate"] = True
            document["next_steps"] = ["the check passed in the baseline's preflight: something changed since (permissions, plugins, the upgrade) - "
                                      "compare the request with the baseline's and fix it before taking the snapshot"]
        return document

    def to_dict(self) -> dict[str, Any]:
        """
        The report as JSON (preflight.json, the manifest): status, duration, masked identity, checks, counts. No secret:
        messages are sanitized.

        :return:
        """

        return {"status": self.status, "checked": self.checked, "duration_ms": self.duration_ms, "identity": self.identity,
                "gate_failed": self.gate_failed, "checks": [self.check_document(check) for check in self.checks], "counts": self.counts()}


class PreflightError(SnapshotError):
    """
    The preflight failed: no snapshot was created. One failure is reported with its message as is; several are listed,
    each with its fix.
    """

    def __init__(self, report: PreflightReport) -> None:
        self.report = report
        failures = report.failures
        if len(failures) == 1:
            message = report.results[failures[0].id].message
        else:
            message = f"{len(failures)} preflight checks failed:\n" + "\n".join(
                f"- [{check.id}] {report.results[check.id].message}" + (f" Fix: {check.fix}" if check.fix else "")
                + (" (passed in the baseline: regression candidate)" if check.id in report.regression_candidates else "") for check in failures)
        super().__init__(message)


def _run_one(check: PreflightCheck, run: PreflightRun) -> PreflightResult:
    """
    Run a check, an exception becoming a failed result.

    :param check:
    :param run:
    :return:
    """

    started = time.monotonic()
    try:
        result = check.run(run)
        if not isinstance(result, PreflightResult) or result.outcome not in PREFLIGHT_OUTCOMES:
            result = PreflightResult.failed(f"{check.title}: the check returned no valid result")
    except Exception as error_inst:  # pylint: disable= broad-exception-caught
        result = PreflightResult.failed(sanitize_message(f"{check.title}: {type(error_inst).__name__}: {error_inst}"))
    result.duration_ms = round((time.monotonic() - started) * 1000)
    return result


class PreflightRunner:
    """
    Runs the gate, then the lanes in parallel, with the pool sizes and timeouts.
    """

    def __init__(self, check_timeout: float = DEFAULT_CHECK_TIMEOUT_SECONDS, total_timeout: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
                 lane_pools: dict[str, int] | None = None) -> None:
        self.check_timeout = check_timeout
        self.total_timeout = total_timeout
        self.lane_pools = {**DEFAULT_LANE_POOLS, **(lane_pools or {})}

    def run(self, checks: Sequence[PreflightCheck], run: PreflightRun, identity: dict[str, Any] | None = None) -> PreflightReport:
        """
        Run every check; never raises.

        :param checks:
        :param run:
        :param identity: masked, recorded in the report
        :return:
        """

        started = time.monotonic()
        report = PreflightReport(list(checks), run.results, identity=dict(identity or {}))
        for check in [check for check in checks if check.stage == STAGE_GATE]:
            run.results[check.id] = _run_one(check, run)
            if check.required and run.results[check.id].outcome == PREFLIGHT_FAILED:
                report.gate_failed = True
                report.duration_ms = round((time.monotonic() - started) * 1000)
                return report
        lanes: dict[str, list[PreflightCheck]] = {}
        for check in checks:
            if check.stage != STAGE_GATE:
                lanes.setdefault(check.lane, []).append(check)
        if lanes:
            # The lanes read a frozen copy of the gate's results; their own results go to the report.
            self._run_lanes(lanes, PreflightRun(run.options, run.clock, run.baseline, dict(run.results)), run.results, started)
        report.duration_ms = round((time.monotonic() - started) * 1000)
        return report

    def _run_lanes(self, lanes: dict[str, list[PreflightCheck]], run: PreflightRun, results: dict[str, PreflightResult], started: float) -> None:
        """
        Every lane in parallel, each on its own pool; a check over check_timeout, or not done at total_timeout, fails.

        :param lanes:
        :param run: what the checks see
        :param results: where the results go
        :param started:
        :return:
        """

        pools = {lane: concurrent.futures.ThreadPoolExecutor(max_workers=max(self.lane_pools.get(lane, DEFAULT_LANE_POOL), 1),
                                                             thread_name_prefix=f"preflight-{lane}") for lane in lanes}
        submitted: dict[str, float] = {}
        futures: dict[concurrent.futures.Future[PreflightResult], PreflightCheck] = {}
        try:
            for lane, lane_checks in lanes.items():
                futures.update({pools[lane].submit(self._timed, check, run, submitted): check for check in lane_checks})
            pending = set(futures)
            while pending and self.total_timeout - (time.monotonic() - started) > 0:
                done, pending = concurrent.futures.wait(pending, timeout=min(self.total_timeout - (time.monotonic() - started), 0.05),
                                                        return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    results[futures[future].id] = self._checked_duration(futures[future], future.result())
                pending = self._expire(pending, futures, submitted, results)
            for future in pending:
                results[futures[future].id] = PreflightResult.failed(f"{futures[future].title}: not {'finished' if futures[future].id in submitted else 'run'} "
                                                                     f"within the preflight's {self.total_timeout:g} s")
        finally:
            for pool in pools.values():
                pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _timed(check: PreflightCheck, run: PreflightRun, submitted: dict[str, float]) -> PreflightResult:
        """
        Run a check in a lane's pool, recording when it started.

        :param check:
        :param run:
        :param submitted:
        :return:
        """

        submitted[check.id] = time.monotonic()
        return _run_one(check, run)

    def _checked_duration(self, check: PreflightCheck, result: PreflightResult) -> PreflightResult:
        """
        A finished check that took longer than check_timeout failed.

        :param check:
        :param result:
        :return:
        """

        if result.duration_ms > self.check_timeout * 1000:
            return PreflightResult.failed(f"{check.title}: timed out after {self.check_timeout:g} s", result.status_code, result.request)
        return result

    def _expire(self, pending: set[Any], futures: dict[Any, PreflightCheck], submitted: dict[str, float], results: dict[str, PreflightResult]) -> set[Any]:
        """
        The running checks over check_timeout fail now (their threads are left to finish).

        :param pending:
        :param futures:
        :param submitted:
        :param results:
        :return: the still pending futures
        """

        still_pending = set()
        for future in pending:
            check = futures[future]
            if check.id in submitted and time.monotonic() - submitted[check.id] > self.check_timeout:
                results[check.id] = PreflightResult.failed(f"{check.title}: timed out after {self.check_timeout:g} s")
            else:
                still_pending.add(future)
        return still_pending


def incomplete_message(manifest: dict[str, Any], settings: Any) -> str:
    """
    The error of a new snapshot while one of the same server is not complete.

    :param manifest: the incomplete snapshot's
    :param settings: the StorageSettings (server label, tool names)
    :return:
    """

    return (f"Snapshot {manifest.get('snapshot_id')} of this {settings.server_label} is {manifest.get('status')}. Continue "
            f"it with {settings.tool('create')}(label={manifest.get('label')!r}, snapshot_id={manifest.get('snapshot_id')!r}) or "
            f"delete it with {settings.tool('delete')}(snapshot_id={manifest.get('snapshot_id')!r}) before starting a new one")


def local_checks(storage: Any, server_key: str, product: str, format_version: str, options: Any, baseline: dict[str, Any] | None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 now: Callable[[], Any], min_free_bytes: int = MIN_FREE_BYTES) -> list[PreflightCheck]:
    """
    The engine's local lane.

    :param storage: the SnapshotStorage
    :param server_key: the server the snapshot is of
    :param product: the provider's name
    :param format_version: the provider's snapshot format
    :param options:
    :param baseline: the baseline manifest, None - no baseline
    :param now: the snapshotter's clock now
    :param min_free_bytes:
    :return:
    """

    def storage_check(_: PreflightRun) -> PreflightResult:
        storage.ensure()
        probe = storage.root / ".preflight-probe"
        probe.write_bytes(b"horey")
        probe.unlink()
        free = shutil.disk_usage(storage.root).free
        if free < min_free_bytes:
            return PreflightResult.failed(f"Only {free // (1024 * 1024)} MiB free under {storage.root}, at least {min_free_bytes // (1024 * 1024)} MiB needed")
        return PreflightResult.passed({"free_bytes": free})

    def incomplete_check(_: PreflightRun) -> PreflightResult:
        blocking = [manifest for manifest in storage.list_manifests() if manifest.get("server_key") == server_key
                    and manifest.get("status") in ("running", "incomplete")]
        return PreflightResult.failed(incomplete_message(blocking[0], storage.settings)) if blocking else PreflightResult.passed()

    def retention_check(_: PreflightRun) -> PreflightResult:
        kept = [manifest for manifest in storage.list_manifests() if manifest.get("server_key") == server_key]
        protected = {baseline.get("snapshot_id")} if baseline else set()
        candidates = [manifest for manifest in kept if manifest.get("snapshot_id") not in protected]
        evicted = min(candidates, key=storage.age_key).get("snapshot_id") if len(kept) >= storage.retention_limit and candidates else None
        return PreflightResult.passed({"would_delete": evicted}, f"the new snapshot deletes {evicted}" if evicted else "no snapshot is deleted")

    def baseline_check(_: PreflightRun) -> PreflightResult:
        if baseline is None:
            return PreflightResult.passed(message="no baseline")
        problems = []
        if baseline.get("status") != "complete":
            problems.append(f"it is {baseline.get('status')}")
        if baseline.get("server_key") != server_key:
            problems.append(f"it is of another server ({baseline.get('server_key')})")
        if baseline.get("product", product) != product:
            problems.append(f"it is a {baseline.get('product')} snapshot")
        if str(baseline.get("format_version") or "0").split(".", maxsplit=1)[0] != format_version.split(".", maxsplit=1)[0]:
            problems.append(f"its format {baseline.get('format_version')} is not {format_version.split('.', maxsplit=1)[0]}.x")
        if problems:
            return PreflightResult.failed(f"Baseline snapshot {baseline.get('snapshot_id')} can not be replayed: {', '.join(problems)}")
        return PreflightResult.passed()

    def options_check(_: PreflightRun) -> PreflightResult:
        options.validate()
        return PreflightResult.passed()

    def clock_check(run: PreflightRun) -> PreflightResult:
        server_times = [result.data.get("server_time") for result in list(run.results.values()) if result.data.get("server_time")]
        server_time = parse_iso(str(server_times[0])) if server_times else None
        if server_time is None:
            return PreflightResult.not_available("the server did not report its time")
        skew = abs((now() - server_time).total_seconds())
        if skew > MAX_CLOCK_SKEW_SECONDS:
            return PreflightResult.failed(f"This host's clock is {skew:.0f} s off the server's (at most {MAX_CLOCK_SKEW_SECONDS} s): the anchor depends on it")
        return PreflightResult.passed({"skew_seconds": round(skew, 3)})

    def check(check_id: str, title: str, run: Callable[[PreflightRun], PreflightResult], fix: str) -> PreflightCheck:
        return PreflightCheck(check_id, area="local", lane=LANE_LOCAL, title=title, run=run, fix=fix)

    return [check("local.storage", "The snapshot storage is writable and has room", storage_check,
                  f"set {storage.settings.environment_variable} to a writable directory with room"),
            check("local.incomplete_snapshot", "No incomplete snapshot of the server", incomplete_check, "continue or delete the incomplete snapshot"),
            check("local.retention", "Retention preview", retention_check, ""),
            check("local.baseline", "The baseline can be replayed", baseline_check, "take a new baseline with this horey version"),
            check("local.options", "The options are valid", options_check, "correct the options"),
            check("local.clock_skew", "This host's clock agrees with the server's", clock_check, "synchronize this host's clock (NTP)")]


def mark_regression_candidates(report: PreflightReport, baseline: dict[str, Any] | None) -> None:
    """
    The failed checks that passed in the baseline's preflight (its manifest keeps the report): regression candidates.

    :param report:
    :param baseline:
    :return:
    """

    previous = (baseline or {}).get("preflight") or {}
    passed_before = {check.get("id") for check in previous.get("checks") or [] if isinstance(check, dict) and check.get("outcome") == PREFLIGHT_PASSED}
    report.regression_candidates = {check.id for check in report.failures if check.id in passed_before}


def run_preflight(checks: Sequence[PreflightCheck], options: Any, clock: Any, baseline: dict[str, Any] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                  runner: PreflightRunner | None = None, identity: dict[str, Any] | None = None, raise_on_failure: bool = True) -> PreflightReport:
    """
    Run the checks (gate, then lanes); raise PreflightError when a required one fails.

    :param checks:
    :param options:
    :param clock:
    :param baseline: its preflight report marks the regression candidates
    :param runner: default PreflightRunner()
    :param identity: recorded masked
    :param raise_on_failure: False - return the failed report (the read-only preflight tool)
    :return:
    """

    report = (runner or PreflightRunner()).run(checks, PreflightRun(options, clock, baseline), identity)
    users = [result.data.get("user") for result in report.results.values() if result.data.get("user")]
    report.identity = {**{key: value for key, value in report.identity.items() if key != "user"}, **({"user": mask_identity(users[0])} if users else {})}
    mark_regression_candidates(report, baseline)
    if report.failures and raise_on_failure:
        raise PreflightError(report)
    return report


__all__ = ["PreflightRun", "PreflightReport", "PreflightError", "PreflightRunner", "incomplete_message", "local_checks", "mark_regression_candidates", "run_preflight",
           "PREFLIGHT_PASSED", "PREFLIGHT_FAILED", "PREFLIGHT_NOT_AVAILABLE", "PREFLIGHT_WARNING", "STAGE_GATE", "STAGE_LANES"]
