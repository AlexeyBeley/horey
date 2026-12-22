"""
Test support of the snapshot contract, usable by every provider's tests without the engine: in-memory fakes of the
engine's contexts (FakeSnapshotView, FakeCaptureContext, FakeCompareContext, FakeHealthContext, FakeClock), the provider
conformance tests (conformance.ProviderConformanceTests) and the import-boundary checks (boundaries).

The fakes are sequential and keep the files in memory; the findings come from the provider's own catalog, as in the
engine. They are not the engine: no budget, no retries, no threads.
"""

import contextlib
import datetime
import gzip
import json
from typing import Any, Callable, Iterator, Sequence

from horey.snapshot_contract.findings import Finding, FindingCatalog
from horey.snapshot_contract.model import BudgetStop
from horey.snapshot_contract.sanitize import mask_volatile, sanitize, sanitize_message

FAKE_NOW = datetime.datetime(2026, 12, 20, 3, 7, 0, tzinfo=datetime.timezone.utc)


class FakeClock:
    """
    A fixed now, a monotonic clock that moves only when told; slept records every sleep.
    """

    def __init__(self, now: datetime.datetime = FAKE_NOW) -> None:
        self.current = 1000.0
        self.wall = now
        self.slept: list[float] = []

    def monotonic(self) -> float:
        """
        Seconds of the fake monotonic clock.

        :return:
        """

        return self.current

    def sleep(self, seconds: float) -> None:
        """
        Advance the clock.

        :param seconds:
        :return:
        """

        self.slept.append(seconds)
        self.current += seconds

    def now(self) -> datetime.datetime:
        """
        The fixed now.

        :return:
        """

        return self.wall


def _listing(files: dict[str, Any], relative_dir: str) -> list[str]:
    """
    The file names directly under a directory of an in-memory file dict, sorted.

    :param files:
    :param relative_dir:
    :return:
    """

    prefix = relative_dir.rstrip("/") + "/"
    return sorted({path[len(prefix):] for path in files if path.startswith(prefix) and "/" not in path[len(prefix):]})


class FakeSnapshotView:
    """
    A stored snapshot in memory (horey.snapshot_contract's SnapshotView).
    """

    def __init__(self, snapshot_id: str = "20261220T030700Z-fake-000001", manifest: dict[str, Any] | None = None, files: dict[str, Any] | None = None) -> None:
        self.id = snapshot_id
        self.manifest = manifest if manifest is not None else {"snapshot_id": snapshot_id, "status": "complete"}
        self.file_documents = dict(files or {})

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        A file, default when missing.

        :param relative_path:
        :param default:
        :return:
        """

        value = self.file_documents.get(relative_path)
        return default if value is None else value

    def files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory.

        :param relative_dir:
        :return:
        """

        return _listing(self.file_documents, relative_dir)


class _NoClassifier:
    """
    Every error is described by its type and message; nothing is retried.
    """

    @staticmethod
    def is_budget_stop(error: BaseException) -> bool:
        """
        Never.

        :param error:
        :return:
        """

        return isinstance(error, BudgetStop)

    @staticmethod
    def unwrap(error: BaseException) -> BaseException:
        """
        The error itself.

        :param error:
        :return:
        """

        return error

    @staticmethod
    def is_retryable(error: BaseException) -> bool:
        """
        Never.

        :param error:
        :return:
        """

        del error
        return False

    @staticmethod
    def describe(error: BaseException) -> dict[str, Any]:
        """
        Type and sanitized message.

        :param error:
        :return:
        """

        message = sanitize_message(str(error))
        return {"type": type(error).__name__, "message": message, "message_masked": mask_volatile(message)}


class FakeCaptureContext:  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    One create call in memory (horey.snapshot_contract's CaptureContext): files in a dict, jobs run one after the other,
    one attempt per item (errors described by the provider's classifier), no budget unless budget_items is set.
    """

    def __init__(self, options: Any, manifest: dict[str, Any] | None = None, client: Any = None, provider: Any = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 baseline: dict[str, Any] | None = None, baseline_files: dict[str, Any] | None = None, clock: Any = None,
                 budget_items: int | None = None) -> None:
        """
        :param options: the provider's options
        :param manifest: default: a minimal manifest anchored at the fake now
        :param client: the provider's configured client
        :param provider: for its error classifier
        :param baseline: the baseline manifest
        :param baseline_files: the baseline's files
        :param clock: default FakeClock()
        :param budget_items: stop (BudgetStop) after this many attempts, None - never
        """

        self.snapshot_id = (manifest or {}).get("snapshot_id") or "20261220T030700Z-fake-000001"
        self.manifest = manifest if manifest is not None else {"snapshot_id": self.snapshot_id, "anchor_ms": 1797732300000, "plan": {}, "progress": {}}
        self.manifest.setdefault("anchor_ms", 1797732300000)
        self.manifest.setdefault("progress", {})
        self.baseline = baseline
        self.baseline_files = dict(baseline_files or {})
        self.options = options
        self.clock = clock or FakeClock()
        self.client = client
        self.timeout = float(getattr(options, "request_timeout_seconds", 60) or 60)
        self.budget = None
        self.classifier = provider.error_classifier() if provider is not None else _NoClassifier()
        self.files: dict[str, Any] = {}
        self.texts: dict[str, str] = {}
        self.budget_items = budget_items
        self.attempts = 0
        self.saves = 0
        self.abandon = False

    @property
    def anchor_ms(self) -> int:
        """
        The anchor of the manifest.

        :return:
        """

        return int(self.manifest["anchor_ms"])

    @property
    def abandoned(self) -> bool:
        """
        Set abandon to simulate a used up total budget.

        :return:
        """

        return self.abandon

    def can_start(self) -> bool:
        """
        Whether the budget (budget_items) allows another item.

        :return:
        """

        return self.abandon or self.budget_items is None or self.attempts < self.budget_items

    def attempt(self, item_key: str, function: Callable[[], Any]) -> tuple[Any, dict[str, Any]]:
        """
        One attempt; errors described by the classifier.

        :param item_key:
        :param function:
        :return:
        """

        del item_key
        if self.budget_items is not None and self.attempts >= self.budget_items:
            raise BudgetStop()
        self.attempts += 1
        try:
            return function(), {"attempts": 1}
        except BudgetStop:
            raise
        except Exception as raised:  # pylint: disable= broad-exception-caught
            if self.classifier.is_budget_stop(raised):
                raise BudgetStop() from raised
            return None, {"attempts": 1, "error": self.classifier.describe(self.classifier.unwrap(raised))}

    def run_jobs(self, jobs: Iterator[Callable[[], None]]) -> bool:
        """
        Run the jobs one after the other.

        :param jobs:
        :return: False when the budget stopped one
        """

        try:
            for job in jobs:
                if not self.can_start():
                    return False
                job()
        except BudgetStop:
            return False
        return True

    @contextlib.contextmanager
    def slots(self, keys: Sequence[str], ceiling: int) -> Iterator[None]:
        """
        No concurrency: nothing to hold.

        :param keys:
        :param ceiling:
        :return:
        """

        del keys, ceiling
        yield

    def write(self, relative_path: str, document: Any) -> None:
        """
        Store a file, sanitized (JSON round trip, as on disk).

        :param relative_path:
        :param document:
        :return:
        """

        self.files[relative_path] = json.loads(json.dumps(sanitize(document), default=str))

    def write_text(self, relative_path: str, text: str) -> None:
        """
        Store a text file.

        :param relative_path:
        :param text:
        :return:
        """

        self.texts[relative_path] = text

    def write_gzip(self, relative_path: str, document: Any) -> int:
        """
        Store a document, as the engine's gzip files are read back.

        :param relative_path:
        :param document:
        :return: the compressed size
        """

        self.files[relative_path] = json.loads(json.dumps(document, default=str))
        return len(gzip.compress(json.dumps(document, sort_keys=True, default=str).encode("utf-8"), mtime=0))

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        A stored file.

        :param relative_path:
        :param default:
        :return:
        """

        return self.files.get(relative_path, default)

    def has(self, relative_path: str) -> bool:
        """
        Whether a file is stored.

        :param relative_path:
        :return:
        """

        return relative_path in self.files or relative_path in self.texts

    def list_files(self, relative_dir: str) -> list[str]:
        """
        The stored file names of a directory.

        :param relative_dir:
        :return:
        """

        return _listing({**self.files, **self.texts}, relative_dir)

    def read_baseline(self, relative_path: str) -> Any:
        """
        A baseline file.

        :param relative_path:
        :return:
        """

        return self.baseline_files.get(relative_path) if self.baseline is not None else None

    def file_item(self, relative_path: str, kind: str, produce: Callable[[], Any]) -> bool:
        """
        A one-request item, as the engine's.

        :param relative_path:
        :param kind:
        :param produce:
        :return:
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

    def item_done(self, kind: str, error: bool = False) -> None:
        """
        Count a finished item.

        :param kind:
        :param error:
        :return:
        """

        progress = self.manifest.setdefault("progress", {}).setdefault(kind, {"done": 0, "total": 0, "errors": 0})
        progress["done"] = progress.get("done", 0) + 1
        progress["errors"] = progress.get("errors", 0) + (1 if error else 0)

    def guarded(self, path: str, kind: str, job: Callable[[], None]) -> Callable[[], None]:
        """
        A job whose unexpected failure is written to its file.

        :param path:
        :param kind:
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
                self.write(path, {"status": "capture_error", "error": self.internal_error(error_inst), "results": {}})
                self.item_done(kind, error=True)

        return run

    @staticmethod
    def internal_error(error: BaseException) -> dict[str, Any]:
        """
        An unexpected failure as an error document.

        :param error:
        :return:
        """

        message = sanitize_message(f"{type(error).__name__}: {error}")
        return {"type": "internal_error", "message": message, "message_masked": mask_volatile(message)}

    def abandon_error(self) -> dict[str, Any]:
        """
        The error of the items not captured because the total budget was used up.

        :return:
        """

        message = "Not captured: the snapshot's total time budget was used up"
        return {"type": "time_budget_exceeded", "message": message, "message_masked": message}

    def save(self) -> None:
        """
        Count the saves.

        :return:
        """

        self.saves += 1


class _FindingContext:
    """
    The findings of a fake compare or health context, from the provider's catalog.
    """

    def __init__(self, provider: Any) -> None:
        self.catalog = FindingCatalog(provider.categories, provider.finding_settings)
        self.findings: list[Finding] = []

    def new_finding(self, category: str, location: dict[str, Any], conditions: Any = (), **fields: Any) -> Finding:
        """
        A finding of the provider's catalog.

        :param category:
        :param location:
        :param conditions:
        :param fields:
        :return:
        """

        return self.catalog.new_finding(category, location, conditions, **fields)

    def add(self, finding: Finding) -> Finding:
        """
        Keep a finding.

        :param finding:
        :return:
        """

        self.findings.append(finding)
        return finding


class FakeHealthContext(_FindingContext):
    """
    One health check in memory (horey.snapshot_contract's HealthContext).
    """

    def __init__(self, provider: Any, view: FakeSnapshotView, target_version: str | None = None) -> None:
        super().__init__(provider)
        self.view = view
        self.target_version = target_version


class FakeCompareContext(_FindingContext):  # pylint: disable= too-many-instance-attributes
    """
    One comparison in memory (horey.snapshot_contract's CompareContext): no input checks, no grouping.
    """

    def __init__(self, provider: Any, before: FakeSnapshotView, after: FakeSnapshotView, options: Any = None) -> None:
        super().__init__(provider)
        self.provider = provider
        self.before = before
        self.after = after
        self.options = options if options is not None else provider.make_compare_options()
        self.warnings: list[str] = []
        self.partial = False
        self.baseline_matches = after.manifest.get("baseline_snapshot_id") == before.manifest.get("snapshot_id")
        self.state: dict[str, Any] = {}

    def both_have(self, relative_path: str) -> bool:
        """
        Both sides have the file without a capture error.

        :param relative_path:
        :return:
        """

        documents = [view.read(relative_path) for view in (self.before, self.after)]
        return all(isinstance(document, dict) and not document.get("capture_error") for document in documents)

    def mask(self, text: Any) -> str:
        """
        Volatile values masked.

        :param text:
        :return:
        """

        return mask_volatile(text, getattr(self.options, "mask_patterns", ()))

    def evidence(self, before_path: str, after_path: str, pointer: str) -> list[dict[str, Any]]:
        """
        Evidence on both sides.

        :param before_path:
        :param after_path:
        :param pointer:
        :return:
        """

        return [{"side": "before", "snapshot_id": self.before.id, "path": before_path, "pointer": pointer},
                {"side": "after", "snapshot_id": self.after.id, "path": after_path, "pointer": pointer}]

    def run_areas(self) -> list[Finding]:
        """
        Run the provider's areas.

        :return: the findings, not grouped
        """

        for area in self.provider.compare_areas(self):
            area.run(self)
        return self.findings
