"""
Helpers of the OpenSearch REST snapshot tests: the provider on the fake cluster, a capture into horey.snapshot_contract's
FakeCaptureContext (sequential) or into a threaded one (real concurrency, real per-key slots) to prove the request
ceiling.
"""

import concurrent.futures
import contextlib
import threading
from typing import Any, Callable, Iterator, Sequence

from horey.opensearch_api.snapshot_options import OpenSearchSnapshotOptions
from horey.opensearch_api.snapshot_provider import OpenSearchSnapshotProvider
from horey.opensearch_api.testing.opensearch_fake import FINGERPRINT_FIELD, JOB_ID_FIELD, TIMESTAMP_FIELD, FakeOpenSearch, make_api
from horey.snapshot_contract.model import BudgetStop
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock

ANCHOR_MS = 1797732300000  # 2026-12-20T02:05:00Z, one hour before the fake's now rounded down to 5 minutes
SERVER_KEY = "https://search.horey.com:443"
PROFILE = {"index_patterns": ["index_horey-*"], "timestamp_field": TIMESTAMP_FIELD, "fingerprint_fields": [FINGERPRINT_FIELD],
           "job_id_field": JOB_ID_FIELD, "known_oddities": ["index_horey-odd*"]}


def make_provider() -> OpenSearchSnapshotProvider:
    """
    The provider of the fake cluster (install the fake first).
    """

    return OpenSearchSnapshotProvider(make_api(read_only=False), "opensearch_api_configuration_horey.json")


def manifest_of(options: OpenSearchSnapshotOptions, snapshot_id: str = "20261220T030700Z-horey-000001", anchor_ms: int = ANCHOR_MS,
                fake: FakeOpenSearch | None = None) -> dict[str, Any]:
    """
    A manifest as the engine starts it.
    """

    version = fake.version if fake is not None else "3.7.0"
    return {"snapshot_id": snapshot_id, "anchor_ms": anchor_ms, "server_key": SERVER_KEY, "plan": {}, "progress": {}, "status": "running",
            "options": options.to_dict(), "opensearch": {"version": version, "distribution": "opensearch"}, "warnings": []}


class ThreadedCaptureContext(FakeCaptureContext):
    """
    FakeCaptureContext with real concurrency: jobs on a thread pool, slots as per-key bounded semaphores.
    """

    def __init__(self, *args: Any, workers: int = 8, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.workers = workers
        self.semaphores: dict[str, threading.BoundedSemaphore] = {}
        self.lock = threading.Lock()

    def run_jobs(self, jobs: Iterator[Callable[[], None]]) -> bool:
        with concurrent.futures.ThreadPoolExecutor(self.workers) as pool:
            futures = [pool.submit(job) for job in jobs]
        try:
            for future in futures:
                future.result()
        except BudgetStop:
            return False
        return True

    @contextlib.contextmanager
    def slots(self, keys: Sequence[str], ceiling: int) -> Iterator[None]:
        with self.lock:
            semaphores = [self.semaphores.setdefault(key, threading.BoundedSemaphore(ceiling)) for key in sorted(keys)]
        for semaphore in semaphores:
            semaphore.acquire()  # pylint: disable= consider-using-with
        try:
            yield
        finally:
            for semaphore in reversed(semaphores):
                semaphore.release()


def capture(provider: OpenSearchSnapshotProvider, options: OpenSearchSnapshotOptions | None = None, context_class: type = FakeCaptureContext,
            budget_items: int | None = None, manifest: dict[str, Any] | None = None, **kwargs: Any) -> FakeCaptureContext:
    """
    A capture until the end (or the budget): progress, the phases in order, finish when every phase finished.
    """

    options = options or OpenSearchSnapshotOptions(profile=PROFILE)
    ctx = context_class(options, manifest or manifest_of(options), provider.configure_client(30, None, FakeClock()), provider,
                        budget_items=budget_items, **kwargs)
    run(provider, ctx)
    return ctx


def run(provider: OpenSearchSnapshotProvider, ctx: FakeCaptureContext) -> bool:
    """
    One call over a context: True when every phase finished (then finish_capture ran).
    """

    provider.capture_progress(ctx)
    for phase in provider.capture_phases(ctx):
        if not phase.run(ctx):
            return False
        provider.capture_progress(ctx)
    provider.finish_capture(ctx)
    return True
