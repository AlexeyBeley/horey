"""
GithubUIMonitor: in-memory registry of the monitored items and the background refresher.
The only class that talks to GitHub. Every HTTP request of the server is answered from get_snapshot().
"""

# pylint: disable=too-many-instance-attributes

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from horey.github_ui import failure_notes
from horey.github_ui.github_ui_configuration_policy import GithubUIConfigurationPolicy
from horey.github_ui.item_state import FAILED, ItemState, build_item_state, compute_stale
from horey.github_ui.monitored_item import UNCHANGED, MonitoredItem, format_utc
from horey.github_ui.run_selector import select_runs, workflow_run_from_dict
from horey.h_logger import get_logger

logger = get_logger()

PER_PAGE = 100
MAX_PAGES = 5
MAX_NOTE_FETCHES_PER_CYCLE = 4
MAX_NOTE_ATTEMPTS = 4  # the first fetch + at most 3 retries in later cycles
MAX_BACKOFF_INTERVAL_SECONDS = 120
DEFAULT_RETRY_AFTER_SECONDS = 60
MAX_ERROR_LENGTH = 200


class TooManyItemsError(ValueError):
    """
    Adding the items would exceed max_items.
    """


def utc_now() -> datetime:
    """
    Default clock.

    :return:
    """

    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Query:
    """
    One GitHub runs query, shared by the items that differ only by title_contains/description.
    """

    repo: str
    workflow_file: str
    branch: str | None
    event: str | None
    since: datetime

    def path(self, owner: str) -> str:
        """
        Request path.

        :param owner:
        :return:
        """

        return f"/repos/{owner}/{self.repo}/actions/workflows/{self.workflow_file}/runs"

    def params(self, page: int) -> dict:
        """
        Request parameters.

        :param page:
        :return:
        """

        params = {"per_page": PER_PAGE, "created": f">={format_utc(self.since)}"}
        if self.branch is not None:
            params["branch"] = self.branch
        if self.event is not None:
            params["event"] = self.event
        if page > 1:
            params["page"] = page
        return params


@dataclass(frozen=True)
class SnapshotItem:
    """
    One row: the item, its state (None before the first fetch) and when it was added.
    """

    item: MonitoredItem
    state: ItemState
    added_at: datetime


@dataclass(frozen=True)
class Snapshot:
    """
    Immutable copy of everything the renderer needs.
    """

    generated_at: datetime
    since: datetime
    items: tuple
    rate_limit: dict | None
    refresh_interval_seconds: float
    effective_interval_seconds: float
    backoff: bool
    last_refresh_started_at: datetime | None
    last_refresh_finished_at: datetime | None
    refresh_duration_ms: int | None


@dataclass
class _QueryResult:
    runs: list | None = None
    error: str | None = None
    retry_after: datetime | None = None
    rate_limit: dict | None = None


@dataclass
class _NoteEntry:
    note: str | None = None
    failures: int = 0
    done: bool = False


@dataclass
class _CycleCache:
    """
    Refresher-only data (touched by one cycle at a time, never by the request path).
    """

    etags: dict = field(default_factory=dict)  # (path, params tuple) -> (etag, runs dicts)
    retry_after: dict = field(default_factory=dict)  # Query -> datetime
    notes: dict = field(default_factory=dict)  # (repo, run_id, run_attempt) -> _NoteEntry


class GithubUIMonitor:
    """
    Thread safe. All the shared state is guarded by self._lock; GitHub calls happen outside it.
    """

    def __init__(self, configuration: GithubUIConfigurationPolicy, github_client=None, clock=None):
        self.configuration = configuration
        if github_client is None:
            # pylint: disable=import-outside-toplevel
            from horey.github_api.github_api import GithubAPI
            github_client = GithubAPI(configuration=configuration.make_github_api_configuration())
        self.github_client = github_client
        self.clock = clock or utc_now

        self._lock = threading.Lock()
        self._cycle_lock = threading.Lock()
        self._items: dict[str, MonitoredItem] = {}
        self._added_at: dict[str, datetime] = {}
        self._states: dict[str, ItemState] = {}
        self._since = self.clock().replace(microsecond=0) - timedelta(hours=1)
        self._rate_limit = None
        self._backoff_interval = None
        self._last_refresh_started_at = None
        self._last_refresh_finished_at = None
        self._refresh_duration_ms = None

        self._cache = _CycleCache()
        self._pending_ids: set[str] = set()
        self._pending_all = False
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    # ---------- registry ----------

    def add_items(self, items: list[MonitoredItem]) -> list[tuple[str, bool]]:
        """
        Add items, all or nothing. Adding an existing item (same item_id) returns created False.

        :param items:
        :return: [(item_id, created)]
        """

        ret = []
        with self._lock:
            new_ids = {item.item_id for item in items} - set(self._items)
            if len(self._items) + len(new_ids) > self.configuration.max_items:
                raise TooManyItemsError(f"max_items ({self.configuration.max_items}) would be exceeded")
            now = self.clock()
            for item in items:
                item_id = item.item_id
                created = item_id not in self._items
                if created:
                    self._items[item_id] = item
                    self._added_at[item_id] = now
                ret.append((item_id, created))
        affected = [item_id for item_id, created in ret if created]
        if affected:
            self.refresh_now(affected)
        return ret

    def update_item(self, item_id: str, description: str = None, since=UNCHANGED) -> MonitoredItem:
        """
        Change description and/or since (None clears the per item override).

        :param item_id:
        :param description:
        :param since:
        :return: the updated item. KeyError if missing.
        """

        with self._lock:
            item = self._items[item_id]
            updated = item.with_changes(description=description, since=since)
            self._items[item_id] = updated
        if since is not UNCHANGED:
            self.refresh_now([item_id])
        return updated

    def remove_item(self, item_id: str) -> bool:
        """
        Remove an item.

        :param item_id:
        :return: False if it did not exist.
        """

        with self._lock:
            if item_id not in self._items:
                return False
            del self._items[item_id]
            self._added_at.pop(item_id, None)
            self._states.pop(item_id, None)
            self._pending_ids.discard(item_id)
        return True

    def clear_items(self) -> int:
        """
        Remove all the items.

        :return: number removed.
        """

        with self._lock:
            count = len(self._items)
            self._items.clear()
            self._added_at.clear()
            self._states.clear()
            self._pending_ids.clear()
        return count

    def set_since(self, since: datetime):
        """
        Set the global since.

        :param since: tz-aware UTC.
        :return:
        """

        with self._lock:
            self._since = since
            affected = [item_id for item_id, item in self._items.items() if item.since is None]
        if affected:
            self.refresh_now(affected)

    def get_items(self) -> list[MonitoredItem]:
        """
        Items in insertion order.

        :return:
        """

        with self._lock:
            return list(self._items.values())

    def get_since(self) -> datetime:
        """
        Global since.

        :return:
        """

        with self._lock:
            return self._since

    def effective_interval_seconds(self) -> float:
        """
        Refresh interval, doubled while backing off on the rate limit.

        :return:
        """

        with self._lock:
            return self._backoff_interval or self.configuration.refresh_interval_seconds

    def get_snapshot(self) -> Snapshot:  # pylint: disable=too-many-locals
        """
        Consistent immutable copy. stale is computed against the clock now.

        :return:
        """

        now = self.clock()
        with self._lock:
            items = [(item_id, item, self._states.get(item_id), self._added_at[item_id])
                     for item_id, item in self._items.items()]
            since = self._since
            rate_limit = dict(self._rate_limit) if self._rate_limit else None
            interval = self._backoff_interval or self.configuration.refresh_interval_seconds
            backoff = self._backoff_interval is not None
            started, finished, duration = (self._last_refresh_started_at, self._last_refresh_finished_at,
                                           self._refresh_duration_ms)
        rows = []
        for _, item, state, added_at in items:
            state = state or ItemState()
            stale, age = compute_stale(state.last_success_at, added_at, now, interval)
            rows.append(SnapshotItem(item=item, state=replace(state, stale=stale, stale_age_seconds=age),
                                     added_at=added_at))
        return Snapshot(generated_at=now, since=since, items=tuple(rows), rate_limit=rate_limit,
                        refresh_interval_seconds=self.configuration.refresh_interval_seconds,
                        effective_interval_seconds=interval, backoff=backoff, last_refresh_started_at=started,
                        last_refresh_finished_at=finished, refresh_duration_ms=duration)

    # ---------- lifecycle ----------

    def refresh_now(self, item_ids: list[str] | None = None):
        """
        Schedule an immediate refresh, non-blocking.

        :param item_ids: None - all the items.
        :return:
        """

        with self._lock:
            if item_ids is None:
                self._pending_all = True
            else:
                self._pending_ids.update(item_ids)
        self._wake.set()

    def start(self):
        """
        Start the background refresher (daemon thread).

        :return:
        """

        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="github-ui-refresher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10):
        """
        Stop the background refresher.

        :param timeout:
        :return:
        """

        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _run(self):
        next_full = time.monotonic()
        while not self._stop.is_set():
            self._wake.wait(timeout=max(0.0, next_full - time.monotonic()))
            self._wake.clear()
            if self._stop.is_set():
                break
            with self._lock:
                pending_ids, self._pending_ids = self._pending_ids, set()
                pending_all, self._pending_all = self._pending_all, False
            try:
                if pending_all or time.monotonic() >= next_full:
                    self.refresh_once()
                    next_full = time.monotonic() + self.effective_interval_seconds()
                elif pending_ids:
                    self.refresh_once(item_ids=list(pending_ids))
            except Exception as error:  # pylint: disable=broad-exception-caught
                logger.error(f"Refresh cycle failed: {self._safe_error(error)}")

    # ---------- refresh cycle ----------

    def refresh_once(self, item_ids: list[str] | None = None) -> bool:
        """
        One synchronous refresh cycle. Cycles never overlap.

        :param item_ids: refresh only the queries of these items. None - all.
        :return: False if skipped because another cycle is running.
        """

        if not self._cycle_lock.acquire(blocking=False):  # pylint: disable=consider-using-with
            return False
        try:
            self._refresh_cycle(item_ids)
        finally:
            self._cycle_lock.release()
        return True

    def _refresh_cycle(self, item_ids):  # pylint: disable=too-many-locals
        with self._lock:
            global_since = self._since
            items = {item_id: item for item_id, item in self._items.items()
                     if item_ids is None or item_id in item_ids}
        if not items:
            return

        started = self.clock()
        with self._lock:
            self._last_refresh_started_at = started

        queries: dict[Query, list[str]] = {}
        for item_id, item in items.items():
            queries.setdefault(self._query_of(item, global_since), []).append(item_id)

        results = self._execute_queries(list(queries), started)
        now = self.clock()

        new_states = {}
        errors = {}
        for query, query_item_ids in queries.items():
            result = results[query]
            for item_id in query_item_ids:
                if result.error is not None:
                    errors[item_id] = result.error
                    continue
                item = items[item_id]
                selected, others = select_runs(item, result.runs, global_since)
                state = build_item_state(selected, others, last_success_at=now)
                new_states[item_id] = self._with_note(item, state, global_since)

        self._swap_states(items, new_states, errors, global_since)
        self._update_rate_limit([result.rate_limit for result in results.values() if result.rate_limit])

        if self._fetch_notes(items, new_states):
            self._swap_states(items, {item_id: self._with_note(items[item_id], state, global_since)
                                      for item_id, state in new_states.items()}, {}, global_since)

        finished = self.clock()
        with self._lock:
            self._last_refresh_finished_at = finished
            self._refresh_duration_ms = int((finished - started).total_seconds() * 1000)

    @staticmethod
    def _query_of(item: MonitoredItem, global_since: datetime) -> Query:
        return Query(repo=item.repo, workflow_file=item.workflow_file, branch=item.branch, event=item.event,
                     since=item.effective_since(global_since))

    def _swap_states(self, items, new_states, errors, global_since):
        with self._lock:
            for item_id, cycle_item in items.items():
                current = self._items.get(item_id)
                if current is None or self._query_of(current, self._since) != self._query_of(cycle_item,
                                                                                              global_since):
                    # removed or changed during the cycle: the refresh_now of that change will update it.
                    continue
                if item_id in new_states:
                    self._states[item_id] = new_states[item_id]
                elif item_id in errors:
                    previous = self._states.get(item_id) or ItemState()
                    self._states[item_id] = replace(previous, last_error=errors[item_id])

    def _execute_queries(self, queries: list[Query], now: datetime) -> dict:
        results = {}
        to_run = []
        for query in queries:
            retry_after = self._cache.retry_after.get(query)
            if retry_after is not None and now < retry_after:
                results[query] = _QueryResult(error=f"Rate limited by GitHub until {format_utc(retry_after)}")
            else:
                self._cache.retry_after.pop(query, None)
                to_run.append(query)

        if to_run:
            with ThreadPoolExecutor(max_workers=self.configuration.max_parallel_requests) as executor:
                for query, result in zip(to_run, executor.map(self._execute_query, to_run)):
                    results[query] = result
                    if result.retry_after is not None:
                        self._cache.retry_after[query] = result.retry_after
        return results

    def _execute_query(self, query: Query) -> _QueryResult:
        path = query.path(self.configuration.github_owner)
        runs = []
        rate_limit = None
        try:
            for page in range(1, MAX_PAGES + 1):
                params = query.params(page)
                cache_key = (path, tuple(sorted(params.items())))
                cached = self._cache.etags.get(cache_key)
                status, etag, body, headers = self.github_client.get_conditional(
                    path, params=params, etag=cached[0] if cached else None,
                    timeout=self.configuration.github_timeout_seconds)
                rate_limit = parse_rate_limit(headers) or rate_limit
                if status == 304 and cached is not None:
                    page_runs = cached[1]
                else:
                    page_runs = list((body or {}).get("workflow_runs") or []) if isinstance(body, dict) else []
                    if etag:
                        self._cache.etags[cache_key] = (etag, page_runs)
                runs.extend(page_runs)
                if len(page_runs) < PER_PAGE:
                    break
        except Exception as error:  # pylint: disable=broad-exception-caught
            return _QueryResult(error=self._safe_error(error), retry_after=self._retry_after_of(error),
                                rate_limit=rate_limit)
        return _QueryResult(runs=[workflow_run_from_dict(run) for run in runs], rate_limit=rate_limit)

    def _retry_after_of(self, error: Exception) -> datetime | None:
        response = getattr(error, "response", None)
        if response is None or getattr(response, "status_code", None) not in (403, 429):
            return None
        headers = getattr(response, "headers", None) or {}
        retry_after = _header(headers, "Retry-After")
        text = str(getattr(response, "text", "") or "").lower()
        if retry_after is None and "rate limit" not in text:
            return None
        try:
            seconds = int(retry_after) if retry_after is not None else DEFAULT_RETRY_AFTER_SECONDS
        except ValueError:
            seconds = DEFAULT_RETRY_AFTER_SECONDS
        return self.clock() + timedelta(seconds=max(1, seconds))

    def _update_rate_limit(self, rate_limits: list[dict]):
        if not rate_limits:
            return
        rate_limit = min(rate_limits, key=lambda value: value["remaining"])
        base = self.configuration.refresh_interval_seconds
        with self._lock:
            self._rate_limit = rate_limit
            limit, remaining = rate_limit["limit"], rate_limit["remaining"]
            if limit and remaining < 0.1 * limit:
                current = self._backoff_interval or base
                self._backoff_interval = min(MAX_BACKOFF_INTERVAL_SECONDS, max(current * 2, base))
            elif limit and remaining > 0.2 * limit:
                self._backoff_interval = None

    # ---------- failure notes ----------

    def _note_key(self, item: MonitoredItem, state: ItemState):
        return item.repo, state.run_id, state.run_attempt

    def _with_note(self, item: MonitoredItem, state: ItemState, global_since: datetime) -> ItemState:
        failure_note = None
        if state.status == FAILED:
            entry = self._cache.notes.get(self._note_key(item, state))
            failure_note = entry.note if entry else None
        note = failure_notes.compose_note(state.attempts, item.effective_since(global_since), state.previous_runs,
                                          failure_note)
        return replace(state, note=note)

    def _fetch_notes(self, items: dict, states: dict) -> bool:
        """
        Fetch at most MAX_NOTE_FETCHES_PER_CYCLE missing failure notes.

        :return: True if any note was fetched.
        """

        keys = []
        for item_id, state in states.items():
            if state.status != FAILED or state.run_id is None:
                continue
            key = self._note_key(items[item_id], state)
            entry = self._cache.notes.get(key)
            if (entry is None or (not entry.done and entry.failures < MAX_NOTE_ATTEMPTS)) and key not in keys:
                keys.append(key)
        keys = keys[:MAX_NOTE_FETCHES_PER_CYCLE]
        if not keys:
            return False

        def fetch(key):
            repo, run_id, run_attempt = key
            try:
                analysis = self.github_client.analyze_workflow_run_failures(repo, run_id, run_attempt=run_attempt,
                                                                            context_lines=0)
                return key, failure_notes.build_failure_note(analysis), None
            except Exception as error:  # pylint: disable=broad-exception-caught
                return key, None, error

        with ThreadPoolExecutor(max_workers=min(len(keys), self.configuration.max_parallel_requests)) as executor:
            for key, note, error in executor.map(fetch, keys):
                entry = self._cache.notes.setdefault(key, _NoteEntry())
                if error is None:
                    entry.note, entry.done = note, True
                else:
                    entry.failures += 1
                    entry.note = failure_notes.FAILURE_DETAILS_UNAVAILABLE
                    logger.warning(f"Failure note fetch failed for run {key[1]}: {self._safe_error(error)}")
        return True

    def _safe_error(self, error: Exception) -> str:
        """
        Short error text without secrets.

        :param error:
        :return:
        """

        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)
        text = f"HTTP {status_code}" if status_code is not None else f"{type(error).__name__}: {error}"
        for secret in (self.configuration.github_pat, self.configuration.control_token):
            if secret:
                text = text.replace(secret, "***")
        return text[:MAX_ERROR_LENGTH]


def _header(headers, name):
    for key, value in (headers or {}).items():
        if key.lower() == name.lower():
            return value
    return None


def parse_rate_limit(headers) -> dict | None:
    """
    {remaining, limit, reset_at} from X-RateLimit-* headers.

    :param headers:
    :return:
    """

    remaining, limit, reset = (_header(headers, f"X-RateLimit-{name}") for name in ("Remaining", "Limit", "Reset"))
    if remaining is None or limit is None:
        return None
    try:
        reset_at = format_utc(datetime.fromtimestamp(int(reset), tz=timezone.utc)) if reset is not None else None
        return {"remaining": int(remaining), "limit": int(limit), "reset_at": reset_at}
    except ValueError:
        return None
