"""
The protocols of the snapshot contract: what a provider implements (SnapshotProviderDescriptor for everything offline,
SnapshotProvider for a live capture) and the contexts the engine implements and passes to the provider's hooks
(CaptureContext, CompareContext, HealthContext, PreflightContext, SnapshotView). horey.snapshot_contract.testing holds
in-memory fakes of the contexts, so a provider is tested without the engine.
"""

import contextlib
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from horey.snapshot_contract.findings import Finding, FindingCatalog
from horey.snapshot_contract.model import (Area, FindingCategory, FindingSettings, Identity, Phase, PreflightCheck, ReportProfile, SnapshotOptionsBase,
                                           StorageSettings)


class ErrorClassifier(Protocol):
    """
    How the engine treats a provider's errors: a budget stop (the item waits for the next call), retryable (retried
    with backoff), or recorded in the item's file (describe).
    """

    def is_budget_stop(self, error: BaseException) -> bool:
        """
        The client stopped because the call's deadline would be passed.

        :param error:
        :return:
        """

    def unwrap(self, error: BaseException) -> BaseException:
        """
        The error to judge and describe, e.g. the HTTP error a client wrapped in a TimeoutError.

        :param error:
        :return:
        """

    def is_retryable(self, error: BaseException) -> bool:
        """
        Worth another attempt: timeouts, connection errors, 429 and 5xx.

        :param error: unwrapped
        :return:
        """

    def describe(self, error: BaseException) -> dict[str, Any]:
        """
        A structured error for an item file: {"type", "message" (sanitized), "message_masked", "status_code" (HTTP)}.

        :param error: unwrapped
        :return:
        """


class SnapshotView(Protocol):
    """
    Read access to one stored snapshot.
    """

    id: str
    manifest: dict[str, Any]

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        A JSON file of the snapshot, default when it is missing or unreadable.

        :param relative_path:
        :param default:
        :return:
        """

    def files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory of the snapshot, sorted; [] when it does not exist.

        :param relative_dir:
        :return:
        """


class CaptureContext(Protocol):  # pylint: disable= too-many-public-methods
    """
    One create call of a snapshot, implemented by the engine: budget, retries, concurrency, slots and the files.
    """

    snapshot_id: str
    manifest: dict[str, Any]
    baseline: dict[str, Any] | None
    options: SnapshotOptionsBase
    clock: Any
    client: Any
    timeout: float
    budget: float | None

    @property
    def anchor_ms(self) -> int:
        """
        The instant every window of the snapshot ends at (epoch milliseconds).

        :return:
        """

    @property
    def abandoned(self) -> bool:
        """
        max_total_seconds is used up: items are recorded as not captured (abandon_error) instead of being captured.

        :return:
        """

    def can_start(self) -> bool:
        """
        Whether a new item may start within the call's budget.

        :return:
        """

    def attempt(self, item_key: str, function: Callable[[], Any]) -> tuple[Any, dict[str, Any]]:
        """
        Call function with the retry policy; raises BudgetStop when the budget does not allow it.

        :param item_key: carries the attempts across calls
        :param function:
        :return: (result or None, {"attempts", "error" (on failure)})
        """

    def run_jobs(self, jobs: Iterator[Callable[[], None]]) -> bool:
        """
        Run jobs, at most options.concurrency at once; no job starts once the budget says so.

        :param jobs: built lazily, in the calling thread
        :return: True when every job ran
        """

    def slots(self, keys: Sequence[str], ceiling: int) -> contextlib.AbstractContextManager[None]:
        """
        Hold one slot of each key (process wide: shared by every run), at most ceiling holders per key at once.

        :param keys: e.g. ["<server key>#datasource:<uid>"]
        :param ceiling:
        :return:
        """

    def write(self, relative_path: str, document: Any) -> None:
        """
        Write an item file, sanitized.

        :param relative_path:
        :param document:
        :return:
        """

    def write_text(self, relative_path: str, text: str) -> None:
        """
        Write a text file.

        :param relative_path:
        :param text:
        :return:
        """

    def write_gzip(self, relative_path: str, document: Any) -> int:
        """
        Write a gzip compressed JSON file (byte-identical for equal documents).

        :param relative_path:
        :param document:
        :return: the compressed size
        """

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        Read an item file of this snapshot.

        :param relative_path:
        :param default:
        :return:
        """

    def has(self, relative_path: str) -> bool:
        """
        Whether an item file exists.

        :param relative_path:
        :return:
        """

    def list_files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory of this snapshot.

        :param relative_dir:
        :return:
        """

    def read_baseline(self, relative_path: str) -> Any:
        """
        A file of the baseline, None without a baseline or file.

        :param relative_path:
        :return:
        """

    def file_item(self, relative_path: str, kind: str, produce: Callable[[], Any]) -> bool:
        """
        A one-request item: skipped when its file exists, else produced (with retries) and written.

        :param relative_path:
        :param kind: progress key
        :param produce:
        :return: False when the budget stopped it
        """

    def item_done(self, kind: str, error: bool = False) -> None:
        """
        Count a finished item.

        :param kind: progress key
        :param error:
        :return:
        """

    def guarded(self, path: str, kind: str, job: Callable[[], None]) -> Callable[[], None]:
        """
        A job whose unexpected failure is written to its item file instead of leaving the item pending.

        :param path:
        :param kind:
        :param job:
        :return:
        """

    def internal_error(self, error: BaseException) -> dict[str, Any]:
        """
        An unexpected failure of the capture code on an item, as an error document.

        :param error:
        :return:
        """

    def abandon_error(self) -> dict[str, Any]:
        """
        The error of an item not captured because max_total_seconds was used up.

        :return:
        """

    def save(self) -> None:
        """
        Write the manifest now (progress, pending attempts, time used).

        :return:
        """


class FindingContext(Protocol):
    """
    What the compare and health contexts share: make findings of the provider's categories and keep them.
    """

    catalog: FindingCatalog
    findings: list[Finding]

    def new_finding(self, category: str, location: dict[str, Any], conditions: Any = (), **fields: Any) -> Finding:
        """
        A finding of a category of the provider's catalog (not kept: see add).

        :param category:
        :param location:
        :param conditions:
        :param fields:
        :return:
        """

    def add(self, finding: Finding) -> Finding:
        """
        Keep a finding.

        :param finding:
        :return:
        """


class HealthContext(FindingContext, Protocol):
    """
    One health check of one snapshot.
    """

    view: SnapshotView
    target_version: str | None


class CompareContext(FindingContext, Protocol):
    """
    One comparison of two snapshots.
    """

    options: Any
    before: SnapshotView
    after: SnapshotView
    warnings: list[str]
    partial: bool
    baseline_matches: bool
    state: dict[str, Any]

    def both_have(self, relative_path: str) -> bool:
        """
        Whether both snapshots captured a file without a capture error.

        :param relative_path:
        :return:
        """

    def mask(self, text: Any) -> str:
        """
        A text as compared: volatile values masked (unless masking is off).

        :param text:
        :return:
        """

    def evidence(self, before_path: str, after_path: str, pointer: str) -> list[dict[str, Any]]:
        """
        Evidence on both sides.

        :param before_path:
        :param after_path:
        :param pointer: a JSON pointer, e.g. "/results/A"
        :return:
        """


class PreflightContext(Protocol):
    """
    One preflight run: the options, the clock, the results of the checks that ran before (the gate's, for the lanes).
    """

    options: SnapshotOptionsBase
    clock: Any
    baseline: dict[str, Any] | None
    results: dict[str, Any]


class SnapshotProviderDescriptor(Protocol):
    """
    A product, statically: enough for everything offline (compare, health, list, get, delete).
    """

    name: str
    contract_version: str
    format_version: str
    tool_label: str
    tool_version_key: str
    storage_settings: StorageSettings
    finding_settings: FindingSettings
    categories: Mapping[str, FindingCategory]
    report_profile: ReportProfile
    local_preflight: bool

    def make_compare_options(self, **raw: Any) -> Any:
        """
        Typed compare options (a CompareOptionsBase) from tool or CLI arguments (unknown keys ignored).

        :param raw:
        :return:
        """

    def compare_areas(self, ctx: CompareContext) -> Sequence[Area]:
        """
        The areas of one comparison, in order.

        :param ctx:
        :return:
        """

    def compare_summary(self, view: SnapshotView) -> dict[str, Any]:
        """
        The product keys of a side in a comparison's inputs, e.g. the product version.

        :param view:
        :return:
        """

    def health_checks(self, ctx: HealthContext) -> None:
        """
        The problems one snapshot shows and the upgrade risks, through ctx.add.

        :param ctx:
        :return:
        """

    def version_of(self, manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        """
        The product version a snapshot was taken of.

        :param manifest:
        :return:
        """


class SnapshotProvider(SnapshotProviderDescriptor, Protocol):
    """
    A product, live: bound to a configured client.
    """

    def make_options(self, **raw: Any) -> SnapshotOptionsBase:
        """
        Typed options from tool or CLI arguments or a manifest's options (unknown keys ignored).

        :param raw:
        :return:
        """

    def error_classifier(self) -> ErrorClassifier:
        """
        How the engine treats the client's errors.

        :return:
        """

    def identity(self) -> Identity:
        """
        The server the provider captures.

        :return:
        """

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> Any:
        """
        A client for one run or preflight: its own request timeout, the run's deadline (clock.monotonic() seconds) and
        clock; the original client is never changed.

        :param timeout:
        :param deadline:
        :param clock:
        :param budget: the call's budget in seconds, None - none
        :return:
        """

    def preflight_checks(self, options: SnapshotOptionsBase) -> Sequence[PreflightCheck]:
        """
        Every access check the capture needs, run before anything is written.

        :param options:
        :return:
        """

    def preflight_record(self, report: Any) -> dict[str, Any]:
        """
        What the manifest keeps of a passed preflight.

        :param report: the engine's preflight report (results by check id, to_dict)
        :return:
        """

    def manifest_fields(self, options: SnapshotOptionsBase, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        """
        The product keys of a new manifest; "warnings" are prepended to the manifest's warnings.

        :param options:
        :param baseline:
        :param preflight: preflight_record
        :return:
        """

    def capture_phases(self, ctx: CaptureContext) -> Sequence[Phase]:
        """
        The capture of one call, in order.

        :param ctx:
        :return:
        """

    def capture_progress(self, ctx: CaptureContext) -> None:
        """
        Before every manifest save: progress per item type and the provider's other manifest keys.

        :param ctx:
        :return:
        """

    def finish_capture(self, ctx: CaptureContext) -> None:
        """
        After the last phase, before the snapshot is complete: counts, errors, final files.

        :param ctx:
        :return:
        """
