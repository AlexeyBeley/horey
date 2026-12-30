"""
Deterministic snapshots of a product, to tell after an upgrade whether anything users rely on changed. The engine runs
a provider's capture phases (horey.snapshot_contract): the product logic is the provider's, the budget, retries,
concurrency, slots, storage, retention, preflight and health report are the engine's.

A snapshot replays exactly: windows are absolute, anchored to a fixed instant (by default an hour before the capture,
so late data has landed), and a snapshot taken with baseline_id reuses the baseline's anchor and what the provider
keeps of it. Differences then come from the product, not from the measurement.

create() is synchronous, bounded and resumable: with max_runtime_seconds it stops starting work when the budget would
be passed, returns status "incomplete", and a call with the snapshot id continues where it stopped. Nothing runs
between calls.

    snapshotter = Snapshotter(provider, SnapshotStorage(provider.storage_settings))
    before = snapshotter.create("before-upgrade")
    ... upgrade ...
    after = snapshotter.create("after-upgrade", baseline_id=before.id)
"""

import concurrent.futures
import contextlib
import dataclasses
import datetime
import random
import re
import secrets
import threading
import time
from typing import Any, Callable, Iterator, Sequence

from horey.h_logger import get_logger
from horey.snapshot_contract.model import BudgetStop, Identity, SnapshotError, SnapshotOptionsBase, StorageSettings
from horey.snapshot_contract.sanitize import mask_volatile, sanitize, sanitize_message
from horey.snapshot_contract.timeutil import compute_anchor, to_iso
from horey.snapshot_contract.versions import parse_version  # pylint: disable= unused-import

from horey.infrastructure_api.snapshot_engine.health import health_check
from horey.infrastructure_api.snapshot_engine.preflight import (PreflightError, PreflightReport, PreflightRunner, incomplete_message,  # pylint: disable= unused-import
                                                               local_checks, run_preflight)
from horey.infrastructure_api.snapshot_engine.report import health_report
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage, utc_now_iso

logger = get_logger()

STATUS_RUNNING, STATUS_INCOMPLETE, STATUS_COMPLETE, STATUS_FAILED = "running", "incomplete", "complete", "failed"
RETRY_BASE_SECONDS = 1.0
RETRY_MAX_BACKOFF_SECONDS = 10.0
# The per request timeout never exceeds this share of max_runtime_seconds, so every call can start some work.
TIMEOUT_SHARE_OF_RUNTIME = 0.8
# A call stops this many seconds before max_runtime_seconds.
DEADLINE_MARGIN_SECONDS = 1.0
PROGRESS_LOG_EVERY = 25


@dataclasses.dataclass
class Snapshot:
    """
    The result of a create call.
    """

    id: str
    status: str
    path: str
    manifest: dict[str, Any]
    deleted_by_retention: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    settings: StorageSettings | None = dataclasses.field(default=None, repr=False, compare=False)

    @property
    def counts(self) -> dict[str, Any]:
        """
        The counts of the manifest.

        :return:
        """

        return self.manifest.get("counts") or {}

    @property
    def errors(self) -> dict[str, int]:
        """
        The error counts per type.

        :return:
        """

        return self.manifest.get("errors") or {}

    def summary(self, max_errors: int = 10) -> dict[str, Any]:
        """
        What a caller needs after a create call. The product version under "<version_block>_version".

        :param max_errors:
        :return:
        """

        manifest = self.manifest
        version_key = self.settings.version_key if self.settings is not None else "product_version"
        version = self.settings.product_version(manifest) if self.settings is not None else None
        ret = {"snapshot_id": self.id, "label": manifest.get("label"), "status": self.status, "created": manifest.get("created"),
               "baseline_snapshot_id": manifest.get("baseline_snapshot_id"), version_key: version,
               "anchor": manifest.get("anchor"), "progress": manifest.get("progress") or {}, "counts": self.counts, "errors": self.errors,
               "first_errors": (manifest.get("error_list") or [])[:max_errors], "deleted_by_retention": self.deleted_by_retention,
               "path": self.path}
        if manifest.get("health_summary"):
            ret["health"] = manifest["health_summary"]
        if manifest.get("warnings"):
            ret["warnings"] = manifest["warnings"]
        if manifest.get("failure"):
            ret["failure"] = manifest["failure"]
        return ret


class SnapshotClock:
    """
    Time for the snapshotter; the tests replace it.
    """

    def monotonic(self) -> float:
        """
        Seconds of a monotonic clock.

        :return:
        """

        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        """
        Sleep.

        :param seconds:
        :return:
        """

        time.sleep(seconds)

    def now(self) -> datetime.datetime:
        """
        The current UTC time.

        :return:
        """

        return datetime.datetime.now(datetime.timezone.utc)


def server_identity(address: str, namespace: str | None = None) -> dict[str, str]:
    """
    The server key (the normalized scheme, host, port and path of the address, plus the namespace when given), the host
    and a link base without credentials, see horey.snapshot_contract.model.Identity.from_address.

    :param address:
    :param namespace: e.g. a Grafana org namespace; None - not part of the key
    :return: {"server_key", "server_host", "server_url"}
    """

    return Identity.from_address(address, namespace).to_dict()


def label_slug(label: str) -> str:
    """
    The label part of a snapshot id: lower case letters, digits and "-", at most 40 characters.

    :param label:
    :return:
    """

    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40].strip("-")
    return slug or "snapshot"


def snapshot_from_storage(storage: SnapshotStorage, snapshot_id: str) -> Snapshot:
    """
    A snapshot's current state from its manifest (no work).

    :param storage:
    :param snapshot_id:
    :return:
    """

    manifest = storage.load_manifest(snapshot_id)
    return Snapshot(snapshot_id, manifest.get("status", ""), str(storage.snapshot_path(snapshot_id)), manifest, manifest.get("retention_deleted") or [],
                    storage.settings)


class ResourceSlots:
    """
    Process wide concurrency slots by key: every run of the process shares them, so two snapshots of one server never
    send more than the ceiling of requests to one resource (a data source, an endpoint) together. The ceiling is part of
    the key: runs with another ceiling use other slots. Counts the holders, for the tests.
    """

    _semaphores: dict[tuple[str, int], threading.BoundedSemaphore] = {}
    _holders: dict[tuple[str, int], int] = {}
    _max_holders: dict[tuple[str, int], int] = {}
    _guard = threading.Lock()

    @classmethod
    @contextlib.contextmanager
    def hold(cls, keys: Sequence[str], ceiling: int) -> Iterator[None]:
        """
        Hold one slot of each key, acquired in key order (no deadlock between runs).

        :param keys:
        :param ceiling: at most this many holders per key
        :return:
        """

        names = [(key, max(int(ceiling), 1)) for key in sorted(set(keys))]
        with cls._guard:
            semaphores = [cls._semaphores.setdefault(name, threading.BoundedSemaphore(name[1])) for name in names]
        acquired = []
        try:
            for name, semaphore in zip(names, semaphores):
                semaphore.acquire()
                acquired.append((name, semaphore))
                with cls._guard:
                    cls._holders[name] = cls._holders.get(name, 0) + 1
                    cls._max_holders[name] = max(cls._max_holders.get(name, 0), cls._holders[name])
            yield
        finally:
            for name, semaphore in reversed(acquired):
                with cls._guard:
                    cls._holders[name] -= 1
                semaphore.release()

    @classmethod
    def max_holders(cls, key: str, ceiling: int) -> int:
        """
        The most holders a key had at once since the process started (or reset).

        :param key:
        :param ceiling:
        :return:
        """

        with cls._guard:
            return cls._max_holders.get((key, max(int(ceiling), 1)), 0)

    @classmethod
    def reset(cls) -> None:
        """
        Forget the counts (tests).

        :return:
        """

        with cls._guard:
            cls._max_holders.clear()


class Snapshotter:
    """
    Creates and continues the snapshots of one provider (one configured server).
    """

    def __init__(self, provider: Any, storage: SnapshotStorage | None = None, configuration_name: str | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 progress_callback: Callable[[int, int], None] | None = None, clock: SnapshotClock | None = None,
                 preflight_runner: PreflightRunner | None = None) -> None:
        """
        :param provider: a horey.snapshot_contract SnapshotProvider
        :param storage: default: the provider's storage settings, the temporary directory
        :param configuration_name: recorded in the manifest (the file name, never credentials)
        :param progress_callback: called with (items done, items known) as items finish
        :param clock: time source, for tests
        :param preflight_runner: pools and timeouts of the preflight, default PreflightRunner()
        """

        self.provider = provider
        self.storage = storage or SnapshotStorage(provider.storage_settings)
        self.configuration_name = configuration_name
        self.progress_callback = progress_callback
        self.clock = clock or SnapshotClock()
        self.preflight_runner = preflight_runner or PreflightRunner()
        self.identity = provider.identity().to_dict()

    @property
    def server_key(self) -> str:
        """
        The server key of the server this snapshotter captures.

        :return:
        """

        return self.identity["server_key"]

    def check_preflight(self, options: SnapshotOptionsBase, baseline: dict[str, Any] | None = None, raise_on_failure: bool = False) -> PreflightReport:
        """
        The provider's access checks (and the engine's local lane when the provider uses it), without creating anything.

        :param options:
        :param baseline: the baseline manifest: checked (local lane), its preflight marks the regression candidates
        :param raise_on_failure: raise PreflightError listing the failures
        :return:
        """

        checks = list(self.provider.preflight_checks(options))
        if getattr(self.provider, "local_preflight", False):
            checks += local_checks(self.storage, self.server_key, self.provider.name, self.provider.format_version, options, baseline, self.clock.now)
        return run_preflight(checks, options, self.clock, baseline, self.preflight_runner, {"server": self.identity["server_host"]}, raise_on_failure)

    def preflight(self, options: SnapshotOptionsBase, baseline: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        The preflight before a create; raises PreflightError listing the failures.

        :param options:
        :param baseline:
        :return: what the manifest keeps of it (the provider's preflight_record)
        """

        return self.provider.preflight_record(self.check_preflight(options, baseline, raise_on_failure=True))

    def create(self, label: str, options: SnapshotOptionsBase | None = None, baseline_id: str | None = None,
               snapshot_id: str | None = None) -> Snapshot:
        """
        Create a snapshot, or continue one (snapshot_id). A new snapshot passes the preflight first (no snapshot is created
        when it fails), then retention keeps at most retention_limit snapshots of the server (never the baseline).

        :param label: free text, its slug is part of the id
        :param options: when continuing only max_runtime_seconds is taken from it (the budget of this call): every other
            option is the manifest's
        :param baseline_id: the snapshot to replay: its anchor and what the provider keeps of it
        :param snapshot_id: continue this snapshot; a complete one is returned as it is
        :return:
        """

        if snapshot_id:
            return self._resume(snapshot_id, options.max_runtime_seconds if options is not None else None)
        if not isinstance(label, str) or not label.strip() or len(label) > 200:
            raise ValueError("label must be a non-empty text of at most 200 characters, e.g. 'before-upgrade'")
        options = options or self.provider.make_options()
        options.validate()
        settings = self.storage.settings
        baseline = self.storage.load_manifest(baseline_id, "baseline snapshot") if baseline_id else None
        if baseline is not None and baseline.get("status") != STATUS_COMPLETE:
            raise SnapshotError(f"Baseline snapshot {baseline_id} is {baseline.get('status')}: continue it with {settings.tool('create')}("
                                f"snapshot_id={baseline_id!r}) until it is complete, then take the replay")
        report = self.check_preflight(options, baseline, raise_on_failure=True)
        preflight = self.provider.preflight_record(report)
        with self.storage.lock_storage():
            for manifest in self.storage.list_manifests():
                if manifest.get("server_key") == self.server_key and manifest.get("status") in (STATUS_RUNNING, STATUS_INCOMPLETE):
                    raise SnapshotError(incomplete_message(manifest, settings))
            deleted = self.storage.apply_retention(self.server_key, {baseline_id} if baseline_id else set())
            manifest = self._initial_manifest(label.strip(), options, baseline, preflight)
            manifest["retention_deleted"] = deleted
            self.storage.write_manifest(manifest["snapshot_id"], manifest)
            if getattr(self.provider, "local_preflight", False):
                self.storage.write_json(manifest["snapshot_id"], "preflight.json", report.to_dict())
        logger.info(f"Created snapshot {manifest['snapshot_id']} of {self.identity['server_host']}, baseline {baseline_id}")
        return self._run(manifest["snapshot_id"], deleted, options.max_runtime_seconds)

    def _initial_manifest(self, label: str, options: SnapshotOptionsBase, baseline: dict[str, Any] | None,
                          preflight: dict[str, Any]) -> dict[str, Any]:
        """
        The manifest of a new snapshot: the generic keys and the provider's (manifest_fields).

        :param label:
        :param options:
        :param baseline:
        :param preflight:
        :return:
        """

        now = self.clock.now()
        if baseline is not None:
            anchor_ms, anchor_source = baseline["anchor_ms"], "baseline"
        else:
            anchor_ms = compute_anchor(options.anchor, options.anchor_lag_minutes, options.anchor_granularity_minutes, now)
            anchor_source = "explicit" if options.anchor not in (None, "") else "computed"
        fields = dict(self.provider.manifest_fields(options, baseline, preflight))
        warnings = list(fields.pop("warnings", None) or [])
        if baseline is not None and baseline.get("server_key") != self.server_key:
            warnings.append(f"The baseline was taken of another server ({baseline.get('server_key')}): comparisons will warn about it")
        snapshot_id = f"{now:%Y%m%dT%H%M%SZ}-{label_slug(label)}-{secrets.token_hex(3)}"
        return {"format_version": self.provider.format_version, "snapshot_id": snapshot_id, "label": label, "created": to_iso(now.replace(microsecond=0)),
                "status": STATUS_RUNNING, "baseline_snapshot_id": baseline.get("snapshot_id") if baseline else None,
                "configuration_name": self.configuration_name, **self.identity,
                "context": {str(key): str(value) for key, value in options.context.items()},
                "anchor": to_iso(anchor_ms), "anchor_ms": anchor_ms, "anchor_source": anchor_source, "options": options.to_dict(), "preflight": preflight,
                "plan": {}, "progress": {}, "counts": {}, "errors": {}, "error_list": [], "pending_attempts": {}, "timings": {}, "active_seconds": 0.0,
                "calls": 0, "started": utc_now_iso(), "updated": utc_now_iso(), "finished": None, "warnings": warnings, "files": {},
                # Orders snapshots created within the same second (the id has seconds only).
                "sequence": time.time_ns(), **fields}

    def _resume(self, snapshot_id: str, max_runtime_seconds: float | None) -> Snapshot:
        """
        Continue a snapshot; a complete or failed one is returned without any work.

        :param snapshot_id:
        :param max_runtime_seconds: this call's budget, None - the manifest's
        :return:
        """

        manifest = self.storage.load_manifest(snapshot_id)
        if manifest.get("status") in (STATUS_COMPLETE, STATUS_FAILED):
            return Snapshot(snapshot_id, manifest["status"], str(self.storage.snapshot_path(snapshot_id)), manifest, settings=self.storage.settings)
        if manifest.get("server_key") != self.server_key:
            raise SnapshotError(f"Snapshot {snapshot_id} is of {manifest.get('server_key')} (configuration {manifest.get('configuration_name')}), "
                                f"not of {self.server_key}: continue it with configuration_name={manifest.get('configuration_name')!r}")
        return self._run(snapshot_id, [], max_runtime_seconds)

    def _run(self, snapshot_id: str, deleted_by_retention: list[dict[str, Any]], max_runtime_seconds: float | None = None) -> Snapshot:
        """
        One bounded call of work on a snapshot, under its lock.

        :param snapshot_id:
        :param deleted_by_retention:
        :param max_runtime_seconds: this call's budget, None - the manifest's
        :return:
        """

        with self.storage.lock(snapshot_id):
            manifest = self.storage.load_manifest(snapshot_id)
            if manifest.get("status") not in (STATUS_COMPLETE, STATUS_FAILED):
                baseline_id = manifest.get("baseline_snapshot_id")
                baseline = self.storage.load_manifest(baseline_id, "baseline snapshot") if baseline_id else None
                ResumableRun(self, manifest, baseline, max_runtime_seconds).execute()
        manifest = self.storage.load_manifest(snapshot_id)
        snapshot = Snapshot(snapshot_id, manifest["status"], str(self.storage.snapshot_path(snapshot_id)), manifest, deleted_by_retention, self.storage.settings)
        if manifest["status"] == STATUS_FAILED:
            raise SnapshotError(f"Snapshot {snapshot_id} failed: {(manifest.get('failure') or {}).get('message')}")
        return snapshot


class ResumableRun:  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    One create call: the provider's phases, each skipping what is done, until the snapshot is complete or the budget is
    used. Implements horey.snapshot_contract's CaptureContext.
    """

    def __init__(self, snapshotter: Snapshotter, manifest: dict[str, Any], baseline: dict[str, Any] | None,
                 max_runtime_seconds: float | None = None) -> None:
        self.snapshotter = snapshotter
        self.provider = snapshotter.provider
        self.storage = snapshotter.storage
        self.clock = snapshotter.clock
        self.manifest = manifest
        self.baseline = baseline
        self.snapshot_id: str = manifest["snapshot_id"]
        self.options = self.provider.make_options(**(manifest.get("options") or {}))
        self.classifier = self.provider.error_classifier()
        self.started = self.clock.monotonic()
        self.accounted = self.started
        self.budget = max_runtime_seconds if max_runtime_seconds is not None else self.options.max_runtime_seconds
        timeout = self.options.request_timeout_seconds
        if self.budget is not None:
            timeout = min(timeout, self.budget * TIMEOUT_SHARE_OF_RUNTIME)
        self.timeout = timeout
        # Small budgets (tests, the library) get proportionally smaller margins.
        deadline = self.started + self.budget - min(DEADLINE_MARGIN_SECONDS, self.budget * 0.1) if self.budget is not None else None
        self.client = self.provider.configure_client(timeout, deadline, self.clock, self.budget)
        self.lock = threading.Lock()
        self.pending_attempts: dict[str, Any] = dict(manifest.get("pending_attempts") or {})
        self.items_done = 0
        self.abandon = False

    # Budget, retries, concurrency.

    @property
    def anchor_ms(self) -> int:
        """
        The instant every window of the snapshot ends at.

        :return:
        """

        return int(self.manifest["anchor_ms"])

    @property
    def abandoned(self) -> bool:
        """
        max_total_seconds is used up: items are recorded as not captured.

        :return:
        """

        return self.abandon

    def can_start(self) -> bool:
        """
        Whether a new item may start: the elapsed time plus the request timeout stays within max_runtime_seconds.

        :return:
        """

        if self.abandon:
            return True
        if self.options.max_total_seconds is not None and self.total_used() >= self.options.max_total_seconds:
            return False
        return self.budget is None or self.clock.monotonic() - self.started + self.timeout <= self.budget

    def total_used(self) -> float:
        """
        The seconds this snapshot's calls have worked, this one included.

        :return:
        """

        return float(self.manifest.get("active_seconds") or 0) + self.clock.monotonic() - self.accounted

    def attempt(self, item_key: str, function: Callable[[], Any]) -> tuple[Any, dict[str, Any]]:
        """
        Call function with the retry policy: errors the provider's classifier calls retryable are retried with
        exponential backoff and jitter, up to retry_attempts attempts and retry_max_seconds. The attempts of an item the
        budget interrupts carry over to the next call.

        :param item_key:
        :param function:
        :return: (result or None, {"attempts", "error" (the classifier's description, on failure)})
        """

        attempts = int((self.pending_attempts.pop(item_key, None) or {}).get("attempts") or 0)
        started = self.clock.monotonic()
        while True:
            attempts += 1
            try:
                return function(), {"attempts": attempts}
            except BudgetStop:
                raise
            except Exception as raised:  # pylint: disable= broad-exception-caught
                if self.classifier.is_budget_stop(raised):
                    if attempts > 1:
                        self.pending_attempts[item_key] = {"attempts": attempts - 1}
                    raise BudgetStop() from raised
                error_inst = self.classifier.unwrap(raised)
                retryable = self.classifier.is_retryable(error_inst)
                if not retryable or attempts >= self.options.retry_attempts or self.clock.monotonic() - started > self.options.retry_max_seconds:
                    if retryable:
                        logger.warning(f"Snapshot {self.snapshot_id}: {item_key} failed after {attempts} attempts: {type(error_inst).__name__}")
                    return None, {"attempts": attempts, "error": self.classifier.describe(error_inst)}
                backoff = min(RETRY_MAX_BACKOFF_SECONDS, RETRY_BASE_SECONDS * 2 ** (attempts - 1)) * (0.5 + random.random() / 2)
                if self.budget is not None and self.clock.monotonic() - self.started + backoff + self.timeout > self.budget:
                    self.pending_attempts[item_key] = {"attempts": attempts, "last_error": type(error_inst).__name__}
                    raise BudgetStop() from error_inst
                logger.info(f"Snapshot {self.snapshot_id}: {item_key} attempt {attempts} failed ({type(error_inst).__name__}), "
                            f"retrying in {backoff:.1f} s")
                self.clock.sleep(backoff)

    def slots(self, keys: Sequence[str], ceiling: int) -> contextlib.AbstractContextManager[None]:
        """
        Hold a process wide slot of each key, at most ceiling holders per key.

        :param keys:
        :param ceiling:
        :return:
        """

        return ResourceSlots.hold(keys, ceiling)

    def run_jobs(self, jobs: Iterator[Callable[[], None]]) -> bool:
        """
        Run jobs, at most `concurrency` at once. No job starts once the budget says so; the running ones are awaited.

        :param jobs: a generator: each job is built (in this thread) only when it can start
        :return: True when every job ran
        """

        complete = True
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.options.concurrency, thread_name_prefix="snapshot") as pool:
            running: set[concurrent.futures.Future[None]] = set()
            while True:
                while len(running) >= self.options.concurrency:
                    done, running = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
                    complete = self._collect(done) and complete
                if not complete or not self.can_start():
                    complete = False
                    break
                try:
                    job = next(jobs)
                except StopIteration:
                    break
                except BudgetStop:
                    complete = False
                    break
                running.add(pool.submit(job))
                if self.options.request_delay_seconds:
                    self.clock.sleep(self.options.request_delay_seconds)
            done, _ = concurrent.futures.wait(running)
            complete = self._collect(done) and complete
        return complete

    def _collect(self, futures: set[concurrent.futures.Future[None]]) -> bool:
        """
        The results of finished jobs.

        :param futures:
        :return: False when one was stopped by the budget
        """

        complete = True
        for future in futures:
            try:
                future.result()
            except BudgetStop:
                complete = False
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                logger.exception(f"Snapshot {self.snapshot_id}: a job failed unexpectedly: {type(error_inst).__name__}")
                complete = False
        return complete

    def item_done(self, kind: str, error: bool = False) -> None:
        """
        Count a finished item, log progress, call the progress callback.

        :param kind: progress key, e.g. "panels"
        :param error:
        :return:
        """

        with self.lock:
            self.items_done += 1
            progress = self.manifest.setdefault("progress", {}).setdefault(kind, {"done": 0, "total": 0, "errors": 0})
            progress["done"] = progress.get("done", 0) + 1
            progress["errors"] = progress.get("errors", 0) + (1 if error else 0)
            done = self.items_done
            total = sum(max(int(item.get("total") or 0), int(item.get("done") or 0)) for item in self.manifest["progress"].values())
        if done % PROGRESS_LOG_EVERY == 0:
            logger.info(f"Snapshot {self.snapshot_id}: {done} items done in this call")
        if self.snapshotter.progress_callback is not None:
            self.snapshotter.progress_callback(done, total)

    # Files.

    def write(self, relative_path: str, document: Any) -> None:
        """
        Write an item file, sanitized.

        :param relative_path:
        :param document:
        :return:
        """

        self.storage.write_json(self.snapshot_id, relative_path, sanitize(document))

    def write_text(self, relative_path: str, text: str) -> None:
        """
        Write a text file.

        :param relative_path:
        :param text:
        :return:
        """

        self.storage.write_text(self.snapshot_id, relative_path, text)

    def write_gzip(self, relative_path: str, document: Any) -> int:
        """
        Write a gzip compressed JSON file.

        :param relative_path:
        :param document:
        :return: the compressed size
        """

        return self.storage.write_gzip_json(self.snapshot_id, relative_path, document)

    def has(self, relative_path: str) -> bool:
        """
        Whether an item file exists.

        :param relative_path:
        :return:
        """

        return self.storage.has_file(self.snapshot_id, relative_path)

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        Read an item file of this snapshot.

        :param relative_path:
        :param default:
        :return:
        """

        return self.storage.read_json(self.snapshot_id, relative_path, default)

    def list_files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory of this snapshot.

        :param relative_dir:
        :return:
        """

        return self.storage.list_files(self.snapshot_id, relative_dir)

    def read_baseline(self, relative_path: str) -> Any:
        """
        Read a file of the baseline, None when there is no baseline or no file.

        :param relative_path:
        :return:
        """

        if self.baseline is None:
            return None
        return self.storage.read_json(self.baseline["snapshot_id"], relative_path, None)

    def file_item(self, relative_path: str, kind: str, produce: Callable[[], Any]) -> bool:
        """
        A one-request item: skipped when its file exists, else produced (with retries) and written; a failure is
        recorded in the file.

        :param relative_path:
        :param kind: progress key
        :param produce: returns the document
        :return: False when the budget stopped it
        """

        if self.has(relative_path):
            return True
        if self.abandon:
            self.write(relative_path, {"capture_error": self.abandon_error()})
            self.item_done(kind, error=True)
            return True
        if not self.can_start():
            return False
        document, info = self.attempt(relative_path, produce)
        if "error" in info:
            document = {"capture_error": info["error"], "attempts": info["attempts"]}
        self.write(relative_path, document)
        self.item_done(kind, error="error" in info)
        return True

    @staticmethod
    def internal_error(error: BaseException) -> dict[str, Any]:
        """
        An unexpected failure of the capture code on an item: recorded so the item is not retried forever.

        :param error:
        :return:
        """

        message = sanitize_message(f"{type(error).__name__}: {error}")
        return {"type": "internal_error", "message": message, "message_masked": mask_volatile(message)}

    def guarded(self, path: str, kind: str, job: Callable[[], None]) -> Callable[[], None]:
        """
        A job whose unexpected failure is written to its item file instead of leaving the item pending.

        :param path: the item file
        :param kind: progress key
        :param job:
        :return:
        """

        def run() -> None:
            try:
                job()
            except BudgetStop:
                raise
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                if self.classifier.is_budget_stop(error_inst):
                    raise BudgetStop() from error_inst
                logger.exception(f"Snapshot {self.snapshot_id}: {path} failed unexpectedly")
                self.write(path, {"status": "capture_error", "error": self.internal_error(error_inst), "results": {}})
                self.item_done(kind, error=True)

        return run

    def abandon_error(self) -> dict[str, Any]:
        """
        The error of the items not captured because max_total_seconds was used up.

        :return:
        """

        message = f"Not captured: the snapshot's total time budget (max_total_seconds={self.options.max_total_seconds}) was used up"
        return {"type": "time_budget_exceeded", "message": message, "message_masked": message}

    # The call.

    def execute(self) -> None:
        """
        Run the provider's phases until the snapshot is complete or the budget is used, then save the manifest.

        :return:
        """

        self.manifest["calls"] = int(self.manifest.get("calls") or 0) + 1
        self.manifest["status"] = STATUS_RUNNING
        if self.options.max_total_seconds is not None and float(self.manifest.get("active_seconds") or 0) >= self.options.max_total_seconds:
            self.abandon = True
        logger.info(f"Snapshot {self.snapshot_id}: call {self.manifest['calls']} started")
        complete = True
        try:
            for phase in self.provider.capture_phases(self):
                phase_started = self.clock.monotonic()
                try:
                    finished = phase.run(self)
                except BudgetStop:
                    finished = False
                timings = self.manifest.setdefault("timings", {})
                timings[phase.name] = round(float(timings.get(phase.name) or 0) + self.clock.monotonic() - phase_started, 3)
                if not finished:
                    complete = False
                    break
            if complete:
                self.finalize()
            elif self.options.max_total_seconds is not None and not self.abandon and self.total_used() >= self.options.max_total_seconds:
                self.manifest.setdefault("warnings", []).append("max_total_seconds was used up: the next call records the rest as not captured")
        except SnapshotError as error_inst:
            self.manifest["status"] = STATUS_FAILED
            self.manifest["failure"] = {"message": str(error_inst)}
            logger.warning(f"Snapshot {self.snapshot_id} failed: {error_inst}")
        finally:
            if self.manifest["status"] == STATUS_RUNNING:
                self.manifest["status"] = STATUS_INCOMPLETE
            self.save()
        logger.info(f"Snapshot {self.snapshot_id}: call {self.manifest['calls']} ended, status {self.manifest['status']}, "
                    f"{self.items_done} items in {self.clock.monotonic() - self.started:.1f} s")

    def save(self) -> None:
        """
        Write the manifest with the progress, the pending attempts and the time used.

        :return:
        """

        self.manifest["pending_attempts"] = dict(sorted(self.pending_attempts.items()))
        now = self.clock.monotonic()
        self.manifest["active_seconds"] = round(float(self.manifest.get("active_seconds") or 0) + now - self.accounted, 3)
        self.accounted = now
        self.manifest["updated"] = utc_now_iso()
        self.provider.capture_progress(self)
        self.storage.write_manifest(self.snapshot_id, self.manifest)

    def finalize(self) -> None:
        """
        The provider's last step (counts, errors), status complete, the health check and the file checksums.

        :return:
        """

        self.provider.finish_capture(self)
        self.manifest["status"] = STATUS_COMPLETE
        self.manifest["finished"] = utc_now_iso()
        self.provider.capture_progress(self)
        findings = health_check(self.storage, self.provider, self.snapshot_id, self.manifest)
        self.write("health/findings.json", {"snapshot_id": self.snapshot_id, "findings": [finding.to_full() for finding in findings]})
        self.write_text("health/report.md", health_report(self.manifest, findings, self.provider.report_profile))
        self.manifest["health_summary"] = {severity: sum(1 for finding in findings if finding.severity == severity) for severity in ("critical", "major", "minor", "info")}
        self.manifest["files"] = self.storage.file_inventory(self.snapshot_id)
        logger.info(f"Snapshot {self.snapshot_id} complete: {self.manifest.get('counts')}, errors {self.manifest.get('errors')}")
