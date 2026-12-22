"""
The health checks of the OpenSearch REST snapshot provider on one snapshot: the problems that exist now and the risks of
upgrading to the target version - cluster and index health, disk above the low watermark, shards per node, heap
pressure, ISM failing on indices, monitors erroring at the anchor, automated snapshots no longer succeeding, long tasks,
indices too old for the target version (the previous major and later are readable), settings the version-pair rules
remove. Indices matching the profile's known oddities are pre_existing.
"""

import fnmatch
from typing import Any

from horey.opensearch_api.snapshot_capture import is_not_available
from horey.opensearch_api.snapshot_options import SnapshotProfile
from horey.opensearch_api.snapshot_rules import index_created_version, matches_any, pair_rules, parse_opensearch_version, readable_by
from horey.snapshot_contract.paths import safe_name

DEFAULT_LOW_WATERMARK = "85%"
DEFAULT_MAX_SHARDS_PER_NODE = 1000
SHARDS_PER_NODE_SHARE = 0.8
HEAP_PERCENT = 85
TASK_SECONDS = 600
BACKUP_HOURS = 24
ACTIVE_REPOSITORY_DAYS = 7


def percent(value: Any) -> float | None:
    """
    "85%" or "85" -> 85.0; None for byte sizes ("100gb") and other values.
    """

    text = str(value or "").strip()
    try:
        return float(text[:-1]) if text.endswith("%") else float(text)
    except ValueError:
        return None


class OpenSearchHealth:
    """
    The health check of one snapshot.
    """

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.view = ctx.view
        options = self.view.manifest.get("options") or {}
        try:
            self.profile = SnapshotProfile.from_dict(options.get("profile"))
        except ValueError:
            self.profile = SnapshotProfile()
        self.target_version = ctx.target_version or options.get("target_version")
        self.version = (self.view.manifest.get("opensearch") or {}).get("version")
        self.step_fields = {"snapshot_id": self.view.id, "period_end": self.view.manifest.get("anchor_ms")}

    def read(self, path: str) -> Any:
        """
        A captured file, None when it is missing, not captured or not available.
        """

        document = self.view.read(path)
        if document is None or (isinstance(document, dict) and (document.get("capture_error") or is_not_available(document))):
            return None
        return document

    def oddity(self, name: str) -> list[str]:
        """
        ["known_oddity"] for an index matching the profile's known oddities.
        """

        return ["known_oddity"] if any(fnmatch.fnmatchcase(name, pattern) for pattern in self.profile.known_oddities) else []

    def add(self, category: str, section: str, item: str, conditions: list[str] | None = None, **fields: Any) -> None:
        """
        Add a finding; fields: the location's key and name, the finding's fields.
        """

        location = {"section": section, "item": item, "key": fields.pop("key", ""), "name": fields.pop("name", "")}
        self.ctx.add(self.ctx.new_finding(category, location, conditions or [], step_fields={**self.step_fields, **fields.pop("step_fields", {})}, **fields))

    def run(self) -> None:
        """
        Every check.
        """

        self.check_health()
        self.check_disk()
        self.check_shards_per_node()
        self.check_heap()
        self.check_ism()
        self.check_monitors()
        self.check_backups()
        self.check_tasks()
        self.check_index_versions()
        self.check_deprecated_settings()

    def setting(self, key: str, default: Any) -> Any:
        """
        A cluster setting: transient, persistent, then the default.
        """

        settings = self.read("cluster/settings.json") or {}
        for scope in ("transient", "persistent", "defaults"):
            if key in (settings.get(scope) or {}):
                return settings[scope][key]
        return default

    def check_health(self) -> None:
        """
        cluster_not_green, index_not_green.
        """

        health = self.read("cluster/health.json")
        if health is None:
            return
        if health.get("status") not in (None, "green"):
            self.add("cluster_not_green", "cluster", "cluster", ["yellow"] if health.get("status") == "yellow" else [], after=health.get("status"),
                     path="cluster/health.json")
        for name, index in (health.get("indices") or {}).items():
            if index.get("status") not in (None, "green"):
                self.add("index_not_green", "indices", name, self.oddity(name), after=index.get("status"))

    def check_disk(self) -> None:
        """
        disk_watermark: a node's disk use above the low watermark (a percentage watermark only).
        """

        watermark = self.setting("cluster.routing.allocation.disk.watermark.low", DEFAULT_LOW_WATERMARK)
        limit = percent(watermark)
        allocation = self.read("cluster/allocation.json") or {}
        if limit is None or not str(watermark).strip().endswith("%"):
            return
        for row in allocation.get("nodes") or []:
            used = percent(row.get("disk.percent"))
            if used is not None and used > limit:
                self.add("disk_watermark", "cluster", str(row.get("node")), before=watermark, after=f"{used:g}%")

    def check_shards_per_node(self) -> None:
        """
        shards_per_node_high: more than SHARDS_PER_NODE_SHARE of cluster.max_shards_per_node per data node.
        """

        shards, nodes = self.read("cluster/shards.json"), self.read("cluster/nodes.json")
        if shards is None or not nodes or not nodes.get("count"):
            return
        data_nodes = sum(1 for node in nodes.get("nodes") or [] if "data" in (node.get("roles") or [])) or int(nodes["count"])
        per_node = sum(int(count) for count in (shards.get("counts") or {}).values()) / data_nodes
        limit = int(self.setting("cluster.max_shards_per_node", DEFAULT_MAX_SHARDS_PER_NODE))
        if per_node > limit * SHARDS_PER_NODE_SHARE:
            self.add("shards_per_node_high", "cluster", "shards", before=limit, after=round(per_node))

    def check_heap(self) -> None:
        """
        jvm_pressure_high: a node's heap above HEAP_PERCENT.
        """

        for node, stats in (self.read("cluster/nodes_stats.json") or {}).items():
            if int(stats.get("heap_used_percent") or 0) > HEAP_PERCENT:
                self.add("jvm_pressure_high", "cluster", node, after=stats.get("heap_used_percent"))

    def check_ism(self) -> None:
        """
        ism_index_failing.
        """

        for name, explain in ((self.read("ism/explain.json") or {}).get("indices") or {}).items():
            if explain.get("failed"):
                self.add("ism_index_failing", "ism", name, self.oddity(name), key=str(explain.get("action")), message=str(explain.get("message") or "failed"))

    def check_monitors(self) -> None:
        """
        monitor_in_error: a dry run at the anchor with an error (the monitor's, its input's or a trigger's).
        """

        monitors = (self.read("alerting/monitors.json") or {}).get("monitors") or {}
        for monitor_id, monitor in sorted(monitors.items()):
            run = self.read(f"alerting/dry_runs/{safe_name(monitor_id)}.json")
            if run is None:
                continue
            errors = [run.get("error"), run.get("input_error")] + [trigger.get("error") for trigger in (run.get("triggers") or {}).values()]
            errors = [str(error) for error in errors if error]
            if errors:
                self.add("monitor_in_error", "alerting", monitor_id, name=str(monitor.get("name") or ""), message=errors[0][:200])

    def check_backups(self) -> None:
        """
        backup_stale: an active repository (a snapshot in the last ACTIVE_REPOSITORY_DAYS) without a successful snapshot in the
        BACKUP_HOURS before the anchor.
        """

        anchor = self.view.manifest.get("anchor_ms")
        repositories = (self.read("backups/repositories.json") or {}).get("names") or []
        for name in repositories:
            snapshots = (self.read(f"backups/snapshots/{safe_name(name)}.json") or {}).get("snapshots") or []
            if anchor is None or not snapshots:
                continue
            newest = max(int(snapshot.get("start_time_in_millis") or 0) for snapshot in snapshots)
            successes = [int(snapshot.get("end_time_in_millis") or 0) for snapshot in snapshots if snapshot.get("state") == "SUCCESS"]
            if newest < anchor - ACTIVE_REPOSITORY_DAYS * 86400000:
                continue
            if not successes or max(successes) < anchor - BACKUP_HOURS * 3600000:
                self.add("backup_stale", "backups", name, before=max(successes) if successes else "never", step_fields={"repository": name})

    def check_tasks(self) -> None:
        """
        heavy_task_running: a task running for more than TASK_SECONDS.
        """

        for task in (self.read("cluster/tasks.json") or {}).get("tasks") or []:
            seconds = int(task.get("running_time_in_nanos") or 0) // 1000000000
            if seconds > TASK_SECONDS:
                self.add("heavy_task_running", "cluster", str(task.get("action")), key=str(task.get("id")), after=seconds,
                         message=str(task.get("description") or "")[:120])

    def check_index_versions(self) -> None:
        """
        index_too_old_for_target: an index created by a version the target version can not read.
        """

        target = parse_opensearch_version(self.target_version)
        if target is None:
            return
        for name in (self.view.manifest.get("plan") or {}).get("indices") or []:
            document = self.read(f"indices/{safe_name(name)}.json")
            created = index_created_version(((document or {}).get("settings") or {}).get("index.version.created"))
            if created is not None and not readable_by(created, target):
                engine = "Elasticsearch" if created[0] == "elasticsearch" else "OpenSearch"
                self.add("index_too_old_for_target", "indices", name, self.oddity(name), before=f"{engine} {'.'.join(map(str, created[1]))}",
                         after=f"OpenSearch {'.'.join(map(str, target))}")

    def check_deprecated_settings(self) -> None:
        """
        deprecated_setting: cluster settings the version-pair rules of the current and target versions remove.
        """

        rules = pair_rules(self.version, self.target_version)
        patterns = tuple(rules.get("removed_settings", ())) + tuple(rules.get("deprecated_settings", ()))
        if not patterns:
            return
        settings = self.read("cluster/settings.json") or {}
        for scope in ("persistent", "transient"):
            for key in sorted(settings.get(scope) or {}):
                if matches_any(key, patterns):
                    self.add("deprecated_setting", "cluster", key, key=scope, after=self.target_version)
