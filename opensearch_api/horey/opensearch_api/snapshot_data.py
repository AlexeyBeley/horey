"""
The data capture of the OpenSearch REST snapshot provider (sections 8 data fingerprints and 9 live check), under the
load safeguards of a production cluster:

    data/plan.json            the data indices, the window, or why the data sections were skipped
    data/<index>/whole.json   documents before the anchor, their first and last time (every data index)
    data/<index>/<day>.json   per day of the data window: the count, per fingerprint field its values, the job ids
                              (distinct count, top ones with their time span)
    live/<index>.json         documents of the last minutes before now (not anchored), took, timed_out, failed shards

Safeguards: every search holds an endpoint slot (ceiling 2) and the governor's permit (halved on HTTP 429, a took above
the profile's slow_took_ms or a search queue, restored step by step after healthy answers); a pause after each search
as long as its took (duty cycle); max_concurrent_shard_requests=1; flat aggregations; the request cache on closed days;
the cluster's health checked before the data and every GUARD_EVERY searches (red, or yellow unless
allow_yellow_cluster, or pending cluster tasks: the snapshot fails with SnapshotError). An after snapshot replays its
baseline's data indices over the same anchor.
"""

import fnmatch
import threading
from typing import Any, Callable

from horey.opensearch_api.opensearch_api import OpensearchAPIError
from horey.opensearch_api.snapshot_capture import REST_CEILING, OpenSearchCapture, is_not_available
from horey.opensearch_api.snapshot_windows import DAY_MS, data_window, day_windows, live_window
from horey.snapshot_contract.model import Phase, SnapshotError
from horey.snapshot_contract.paths import safe_name

GUARD_EVERY = 50
HEALTHY_TO_RESTORE = 20
DUTY_CYCLE = 1.0


class LoadGovernor:
    """
    The pacing of one call's searches.
    """

    def __init__(self, concurrency: int, slow_took_ms: float, sleep: Callable[[float], None]) -> None:
        self.maximum = max(1, min(int(concurrency), REST_CEILING))
        self.limit = self.maximum
        self.slow_took_ms = slow_took_ms
        self.sleep = sleep
        self.in_flight = 0
        self.healthy = 0
        self.searches = 0
        self.backoffs = 0
        self.condition = threading.Condition()

    def acquire(self) -> None:
        """
        Wait for a permit.
        """

        with self.condition:
            while self.in_flight >= self.limit:
                self.condition.wait()
            self.in_flight += 1

    def release(self, pressure: bool) -> None:
        """
        Return a permit; pressure halves the limit, HEALTHY_TO_RESTORE healthy answers raise it by one.
        """

        with self.condition:
            self.in_flight -= 1
            self.searches += 1
            if pressure:
                self.limit = max(1, self.limit // 2)
                self.backoffs += 1
                self.healthy = 0
            else:
                self.healthy += 1
                if self.healthy >= HEALTHY_TO_RESTORE and self.limit < self.maximum:
                    self.limit += 1
                    self.healthy = 0
            self.condition.notify_all()

    def slow_down(self) -> None:
        """
        Halve the limit (a search queue on a node).
        """

        with self.condition:
            self.limit = max(1, self.limit // 2)
            self.backoffs += 1
            self.healthy = 0

    def pressure(self, response: dict[str, Any]) -> bool:
        """
        A search answer showing pressure: slower than slow_took_ms, or timed out.
        """

        return float(response.get("took") or 0) > self.slow_took_ms or bool(response.get("timed_out"))


def time_range(field: str, start_ms: int | None, end_ms: int) -> dict[str, Any]:
    """
    A range filter [start_ms, end_ms) on the timestamp field.
    """

    bounds: dict[str, Any] = {"lt": end_ms, "format": "epoch_millis"}
    if start_ms is not None:
        bounds["gte"] = start_ms
    return {"range": {field: bounds}}


class OpenSearchDataCapture(OpenSearchCapture):
    """
    The data phases of one create call.
    """

    def __init__(self, ctx: Any) -> None:
        super().__init__(ctx)
        self.profile = ctx.options.snapshot_profile
        self.governor = LoadGovernor(ctx.options.concurrency, self.profile.threshold("slow_took_ms"), ctx.clock.sleep)
        self.guard_lock = threading.Lock()

    def phases(self) -> list[Phase]:
        """
        The metadata phases, then data and live.
        """

        return super().phases() + [Phase("data", lambda _ctx: self.phase_data()), Phase("live", lambda _ctx: self.phase_live())]

    # ---- requests ----

    def check_cluster(self) -> None:
        """
        The abort guard: the cluster must be green (or yellow when allowed) with no pending cluster task; a search queue
        on a node slows the searches down.

        :raises SnapshotError:
        """

        stats = self.call(self.api.get_nodes_stats, ("thread_pool",))
        if any(int(((node.get("thread_pool") or {}).get("search") or {}).get("queue") or 0) > 0 for node in (stats.get("nodes") or {}).values()):
            self.governor.slow_down()
        health = self.call(self.api.get_json, "_cluster/health")
        status, pending = health.get("status"), int(health.get("number_of_pending_tasks") or 0)
        allowed = ("green", "yellow") if self.ctx.options.allow_yellow_cluster else ("green",)
        if status not in allowed or pending:
            raise SnapshotError(f"The data sections stopped: the cluster is {status} with {pending} pending cluster tasks (they run only on a "
                                f"{' or '.join(allowed)} cluster without pending tasks, to spare it); snapshot again when it recovered")

    def search(self, index: str, body: dict[str, Any], request_cache: bool) -> dict[str, Any]:
        """
        One data search: the guard every GUARD_EVERY searches, the governor's permit and an endpoint slot,
        max_concurrent_shard_requests=1, the duty cycle pause.
        """

        with self.guard_lock:
            due = self.governor.searches and self.governor.searches % GUARD_EVERY == 0
        if due:
            self.check_cluster()
        params = {"ignore_unavailable": "true", "allow_no_indices": "true", "max_concurrent_shard_requests": "1",
                  "request_cache": "true" if request_cache else "false"}
        body = {"size": 0, "track_total_hits": True, "timeout": f"{int(self.ctx.options.request_timeout_seconds)}s", **body}
        self.governor.acquire()
        response: dict[str, Any] = {}
        pressure = True
        try:
            response = self.call(self.api.get_json, f"{index}/_search", params, "POST", body)
            pressure = self.governor.pressure(response)
        except OpensearchAPIError as error_inst:
            pressure = error_inst.status_code == 429
            raise
        finally:
            self.governor.release(pressure)
        self.ctx.clock.sleep(float(response.get("took") or 0) / 1000 * DUTY_CYCLE)
        return response

    # ---- section 8 ----

    def data_plan(self) -> dict[str, Any]:
        """
        data/plan.json: the data indices (an after snapshot: its baseline's), the window, or why there is no data section.
        """

        start, end = data_window(self.ctx.anchor_ms, self.ctx.options.data_window_days)
        plan: dict[str, Any] = {"window": {"start_ms": start, "end_ms": end, "days": self.ctx.options.data_window_days},
                                "timestamp_field": self.profile.timestamp_field, "indices": [], "skipped": None}
        if not self.ctx.options.include_data:
            plan["skipped"] = "include_data is false"
        elif not self.profile.timestamp_field:
            plan["skipped"] = "the profile has no timestamp_field"
        elif not self.ctx.options.data_patterns:
            plan["skipped"] = "no index patterns (profile index_patterns or index_include)"
        if plan["skipped"]:
            return plan
        baseline_plan = (self.ctx.baseline or {}).get("plan") or {}
        if baseline_plan.get("data_indices") is not None:
            plan["indices"], plan["source"] = list(baseline_plan["data_indices"]), "baseline"
            return plan
        rows = (self.ctx.read("indices/list.json") or {}).get("indices") or []
        excluded = self.ctx.options.index_exclude or []
        plan["indices"] = [row["index"] for row in rows if row.get("status") == "open" and any(fnmatch.fnmatchcase(row["index"], pattern)
                                                                                               for pattern in self.ctx.options.data_patterns)
                           and not any(fnmatch.fnmatchcase(row["index"], pattern) for pattern in excluded)]
        plan["source"] = "indices"
        return plan

    def whole(self, index: str) -> dict[str, Any]:
        """
        data/<index>/whole.json: documents before the anchor, the first and the last time.
        """

        field = self.profile.timestamp_field
        response = self.search(index, {"query": time_range(field, None, self.ctx.anchor_ms),  # type: ignore[arg-type]
                                       "aggs": {"first": {"min": {"field": field}}, "last": {"max": {"field": field}}}}, request_cache=False)
        aggregations = response.get("aggregations") or {}
        return {"index": index, "count": ((response.get("hits") or {}).get("total") or {}).get("value"),
                "first_ms": (aggregations.get("first") or {}).get("value"), "last_ms": (aggregations.get("last") or {}).get("value"),
                "timed_out": response.get("timed_out"), "shards_failed": (response.get("_shards") or {}).get("failed")}

    def day(self, index: str, start_ms: int, end_ms: int, closed: bool) -> dict[str, Any]:
        """
        data/<index>/<day>.json: the day's count, values per fingerprint field, job ids.
        """

        field = self.profile.timestamp_field
        aggregations: dict[str, Any] = {f"values_{position}": {"terms": {"field": name, "size": int(self.profile.threshold("fingerprint_terms_size"))}}
                                        for position, name in enumerate(self.profile.fingerprint_fields)}
        if self.profile.job_id_field:
            aggregations["job_ids"] = {"cardinality": {"field": self.profile.job_id_field}}
            aggregations["top_job_ids"] = {"terms": {"field": self.profile.job_id_field, "size": int(self.profile.threshold("top_job_ids"))},
                                           "aggs": {"first": {"min": {"field": field}}, "last": {"max": {"field": field}}}}
        response = self.search(index, {"query": time_range(field, start_ms, end_ms), **({"aggs": aggregations} if aggregations else {})},  # type: ignore[arg-type]
                               request_cache=closed)
        result = response.get("aggregations") or {}
        fingerprints = {name: {"values": {str(bucket.get("key")): bucket.get("doc_count") for bucket in (result.get(f"values_{position}") or {}).get("buckets") or []},
                               "other": (result.get(f"values_{position}") or {}).get("sum_other_doc_count")}
                        for position, name in enumerate(self.profile.fingerprint_fields)}
        document: dict[str, Any] = {"index": index, "start_ms": start_ms, "end_ms": end_ms, "closed": closed,
                                    "count": ((response.get("hits") or {}).get("total") or {}).get("value"), "fingerprints": fingerprints,
                                    "timed_out": response.get("timed_out"), "shards_failed": (response.get("_shards") or {}).get("failed")}
        if self.profile.job_id_field:
            document["job_ids"] = (result.get("job_ids") or {}).get("value")
            document["top_job_ids"] = [{"key": bucket.get("key"), "count": bucket.get("doc_count"), "first_ms": (bucket.get("first") or {}).get("value"),
                                        "last_ms": (bucket.get("last") or {}).get("value")} for bucket in (result.get("top_job_ids") or {}).get("buckets") or []]
        return document

    def day_entries(self, index: str) -> list[tuple[str, Callable[[], Any]]]:
        """
        The day items of an index: the window's days the index has documents in.
        """

        whole = self.ctx.read(f"data/{safe_name(index)}/whole.json") or {}
        if whole.get("capture_error") or whole.get("first_ms") is None:
            return []
        first, last = int(whole["first_ms"]), int(whole["last_ms"])
        return [(f"data/{safe_name(index)}/{window.day}.json", lambda window=window: self.day(index, window.start_ms, window.end_ms, window.closed))
                for window in day_windows(self.ctx.anchor_ms, self.ctx.options.data_window_days) if first < window.end_ms and last >= window.start_ms]

    def phase_data(self) -> bool:
        """
        Section 8: the plan, the cluster check, every index's whole check, then its days.
        """

        if not self.ctx.file_item("data/plan.json", "data", self.data_plan):
            return False
        plan = self.ctx.read("data/plan.json") or {}
        indices = plan.get("indices") or []
        self.plan.setdefault("data_indices", indices)
        if plan.get("skipped") or not indices:
            return True
        if not all(self.ctx.has(f"data/{safe_name(index)}/whole.json") for index in indices):
            self.check_cluster()
        if not self.items("data", [(f"data/{safe_name(index)}/whole.json", lambda index=index: self.whole(index)) for index in indices]):
            return False
        return self.items("data", [entry for index in indices for entry in self.day_entries(index)])

    # ---- section 9 ----

    def live(self, index: str, start_ms: int, end_ms: int) -> dict[str, Any]:
        """
        live/<index>.json.
        """

        response = self.search(index, {"query": time_range(self.profile.timestamp_field, start_ms, end_ms)}, request_cache=False)  # type: ignore[arg-type]
        return {"index": index, "start_ms": start_ms, "end_ms": end_ms, "count": ((response.get("hits") or {}).get("total") or {}).get("value"),
                "took": response.get("took"), "timed_out": response.get("timed_out"), "shards_failed": (response.get("_shards") or {}).get("failed")}

    def phase_live(self) -> bool:
        """
        Section 9: the data indices that had documents in the day before the anchor, over the last minutes before now.
        """

        plan = self.ctx.read("data/plan.json") or {}
        if plan.get("skipped") or not plan.get("indices"):
            return True
        if "live_window" not in self.plan:
            now_ms = int(self.ctx.clock.now().timestamp() * 1000)
            self.plan["live_window"] = list(live_window(now_ms, *self.profile.live_window_minutes))
        start, end = self.plan["live_window"]
        active = []
        for index in plan["indices"]:
            whole = self.ctx.read(f"data/{safe_name(index)}/whole.json") or {}
            if not whole.get("capture_error") and whole.get("last_ms") is not None and int(whole["last_ms"]) >= self.ctx.anchor_ms - DAY_MS:
                active.append(index)
        self.plan.setdefault("live_indices", active)
        return self.items("live", [(f"live/{safe_name(index)}.json", lambda index=index: self.live(index, start, end)) for index in self.plan["live_indices"]])

    # ---- progress and finish ----

    def expected_paths(self) -> dict[str, list[str]]:
        """
        The item files per progress kind, the data sections' included, as far as known.
        """

        paths = super().expected_paths()
        plan = self.ctx.read("data/plan.json")
        indices = plan.get("indices") or [] if isinstance(plan, dict) and not is_not_available(plan) else []
        paths["data"] = ["data/plan.json"] + [f"data/{safe_name(index)}/whole.json" for index in indices]
        paths["data"] += [path for index in indices for path, _ in self.day_entries(index)]
        paths["live"] = [f"live/{safe_name(index)}.json" for index in self.plan.get("live_indices") or []]
        return paths
