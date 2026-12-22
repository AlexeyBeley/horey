"""
The comparison areas of the OpenSearch REST snapshot provider, matching objects by name or id:

    cluster     status, unassigned shards, node count, plugins, cluster settings (expected on an upgrade)
    indices     missing (explained by ISM retention), added, closed, health, aliases, settings, mappings (field types),
                templates
    ism         policies, indices failing
    alerting    monitors (missing, disabled, changed), their dry runs at the anchor (errors, triggers, hits),
                notification channels
    security    roles, role mappings, internal users (reserved ones change with the version)
    dashboards  saved objects per tenant and type
    data        per index the documents before the anchor and per day of the anchored window, the fingerprints (late
                data tolerated only as an increase near the anchor)
    live        ingestion stopped, query latency (cold caches after an upgrade)
    routes      APIs gone after an upgrade, accesses lost
"""

import fnmatch
from typing import Any, Callable

from horey.opensearch_api.snapshot_capture import SAVED_OBJECT_TYPES, is_not_available
from horey.opensearch_api.snapshot_fingerprint import field_types
from horey.opensearch_api.snapshot_options import SnapshotProfile
from horey.opensearch_api.snapshot_rules import matches_any, pair_rules
from horey.snapshot_contract.diff import changes_message, json_diff, values_equal
from horey.snapshot_contract.model import Area
from horey.snapshot_contract.paths import safe_name

STATUS_ORDER = {"green": 0, "yellow": 1, "red": 2}
SECURITY_DOCUMENTS = (("roles", "security_role"), ("role_mappings", "security_mapping"), ("internal_users", "security_user"))
# Monitor keys not compared as a definition change: bookkeeping, and enabled (monitor_disabled reports it).
MONITOR_VOLATILE = ("last_update_time", "schema_version", "user", "enabled")
DAY_MS = 86400000


class OpenSearchComparison:  # pylint: disable= too-many-public-methods
    """
    One comparison's REST areas.
    """

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.before, self.after = ctx.before, ctx.after
        options = self.after.manifest.get("options") or {}
        try:
            self.profile = SnapshotProfile.from_dict(options.get("profile"))
        except ValueError:
            self.profile = SnapshotProfile()
        self.kind, self.target_version = options.get("kind"), options.get("target_version")
        self.versions = ((self.before.manifest.get("opensearch") or {}).get("version"), (self.after.manifest.get("opensearch") or {}).get("version"))
        self.upgraded = None not in self.versions and self.versions[0] != self.versions[1]
        self.rules = pair_rules(*self.versions)

    def areas(self) -> list[Area]:
        """
        The areas, in order.
        """

        return [Area(f"rest_{name}", lambda _ctx, run=run: run()) for name, run in (
            ("cluster", self.compare_cluster), ("indices", self.compare_indices), ("ism", self.compare_ism), ("alerting", self.compare_alerting),
            ("security", self.compare_security), ("dashboards", self.compare_dashboards), ("data", self.compare_data), ("live", self.compare_live),
            ("routes", self.compare_routes))]

    # ---- helpers ----

    def documents(self, path: str) -> tuple[Any, Any] | None:
        """
        A file of both snapshots, None unless both captured it (not_available on either side included).
        """

        if not self.ctx.both_have(path):
            return None
        pair = self.before.read(path), self.after.read(path)
        return None if any(is_not_available(document) for document in pair) else pair

    def add(self, category: str, section: str, item: str, conditions: list[str] | None = None, path: str = "", **fields: Any) -> None:
        """
        Add a finding: location section / item / key / name, evidence of path on both sides, the evidence step.
        """

        location = {"section": section, "item": item, "key": fields.pop("key", ""), "name": fields.pop("name", "")}
        pointer = fields.pop("pointer", "")
        if path:
            fields["evidence"] = self.ctx.evidence(path, path, pointer)
        step_fields = {"snapshot_id": self.after.id, "path": path, **fields.pop("step_fields", {})}
        self.ctx.add(self.ctx.new_finding(category, location, conditions or [], path=path, step_fields=step_fields, **fields))

    def upgrade(self) -> list[str]:
        """
        ["upgrade"] when the version changed between the snapshots.
        """

        return ["upgrade"] if self.upgraded else []

    def oddity(self, name: str) -> list[str]:
        """
        ["known_oddity"] for a name matching the profile's known oddities.
        """

        return ["known_oddity"] if any(fnmatch.fnmatchcase(name, pattern) for pattern in self.profile.known_oddities) else []

    def by_key(self, before: dict[str, Any], after: dict[str, Any], missing: Callable[[str, Any], None], changed: Callable[[str, Any, Any], None],
               added: Callable[[str, Any], None] | None = None) -> None:
        """
        Two dicts by key: missing, changed (not equal), added.
        """

        for key in sorted(set(before) | set(after), key=str):
            if key not in after:
                missing(key, before[key])
            elif key not in before:
                if added is not None:
                    added(key, after[key])
            elif not values_equal(before[key], after[key]) and json_diff(before[key], after[key]):
                changed(key, before[key], after[key])

    # ---- cluster ----

    def compare_cluster(self) -> None:
        """
        Area rest_cluster.
        """

        health = self.documents("cluster/health.json")
        if health is not None:
            before, after = (document.get("status") for document in health)
            if STATUS_ORDER.get(str(after), 0) > STATUS_ORDER.get(str(before), 0):
                self.add("cluster_status_worse", "cluster", "cluster", path="cluster/health.json", pointer="/status", before=before, after=after)
        shards = self.documents("cluster/shards.json")
        if shards is not None:
            before, after = ((document.get("counts") or {}).get("UNASSIGNED", 0) for document in shards)
            if after > before:
                self.add("shards_unassigned", "cluster", "shards", path="cluster/shards.json", pointer="/counts/UNASSIGNED", before=before, after=after)
        nodes = self.documents("cluster/nodes.json")
        if nodes is not None and nodes[0].get("count") != nodes[1].get("count"):
            self.add("node_count_changed", "cluster", "nodes", path="cluster/nodes.json", pointer="/count", before=nodes[0].get("count"),
                     after=nodes[1].get("count"))
        self.compare_plugins()
        self.compare_cluster_settings()

    def compare_plugins(self) -> None:
        """
        Plugins removed, added, with another version.
        """

        plugins = self.documents("cluster/plugins.json")
        if plugins is None:
            return
        path = "cluster/plugins.json"
        expected_removals = tuple(self.rules.get("removed_plugins", ()))
        self.by_key(plugins[0], plugins[1],
                    missing=lambda name, old: self.add("plugin_removed", "cluster", name, ["upgrade"] if name in expected_removals else [], path=path,
                                                       pointer=f"/{name}", before=old.get("versions"),
                                                       **({"severity": "info", "classification": "expected_upgrade_change"} if name in expected_removals else {})),
                    changed=lambda name, old, new: self.add("plugin_version_changed", "cluster", name, [] if self.upgraded else ["no_upgrade"], path=path,
                                                            pointer=f"/{name}/versions", before=", ".join(old.get("versions") or []),
                                                            after=", ".join(new.get("versions") or []))
                    if old.get("versions") != new.get("versions") else None,
                    added=lambda name, new: self.add("plugin_added", "cluster", name, self.upgrade(), path=path, pointer=f"/{name}",
                                                     after=new.get("versions")))

    def compare_cluster_settings(self) -> None:
        """
        Explicit cluster settings per key; defaults removed or changed (expected on an upgrade).
        """

        settings = self.documents("cluster/settings.json")
        if settings is None:
            return
        path = "cluster/settings.json"
        removed_patterns = tuple(self.rules.get("removed_settings", ()))
        for scope in ("persistent", "transient", "defaults"):
            before, after = ((document.get(scope) or {}) for document in settings)
            explicit = scope != "defaults"

            def conditions(key: str, explicit: bool = explicit) -> list[str]:
                return ["upgrade"] if (not explicit and self.upgraded) or matches_any(key, removed_patterns) else []

            self.by_key(before, after,
                        missing=lambda key, old, scope=scope, conditions=conditions: self.add(
                            "cluster_setting_removed", "cluster", key, conditions(key), path=path, key=scope, pointer=f"/{scope}/{key}", before=old),
                        changed=lambda key, old, new, scope=scope, conditions=conditions: self.add(
                            "cluster_setting_changed", "cluster", key, conditions(key), path=path, key=scope, pointer=f"/{scope}/{key}", before=old, after=new),
                        added=(lambda key, new, scope=scope: self.add("cluster_setting_changed", "cluster", key, path=path, key=scope,
                                                                      pointer=f"/{scope}/{key}", before=None, after=new)) if explicit else None)

    # ---- indices ----

    def retention_policies(self) -> set[str]:
        """
        The before snapshot's ISM policies with a delete action.
        """

        policies = (self.before.read("ism/policies.json") or {}).get("policies") or {}
        return {policy_id for policy_id, policy in policies.items() if any("delete" in action for state in policy.get("states") or []
                                                                          for action in state.get("actions") or [] if isinstance(action, dict))}

    def compare_indices(self) -> None:
        """
        Area rest_indices.
        """

        lists = self.documents("indices/list.json")
        if lists is not None:
            before, after = ({row.get("index"): row for row in document.get("indices") or []} for document in lists)
            managed = (self.before.read("ism/explain.json") or {}).get("indices") or {}
            retention = self.retention_policies()
            for name in sorted(set(before) - set(after)):
                explained = (managed.get(name) or {}).get("policy_id") in retention
                self.add("index_missing", "indices", name, ["retention"] if explained else [], path="indices/list.json", pointer="/indices",
                         message="deleted by its ISM retention policy" if explained else "")
            for name in sorted(set(after) - set(before)):
                self.add("index_added", "indices", name, path="indices/list.json", pointer="/indices")
            for name in sorted(set(before) & set(after)):
                self.compare_index_row(name, before[name], after[name])
                self.compare_index(name)
        self.compare_templates()

    def compare_index_row(self, name: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        """
        An index's status and health.
        """

        if before.get("status") == "open" and after.get("status") != "open":
            self.add("index_closed", "indices", name, path="indices/list.json", pointer="/indices", before=before.get("status"), after=after.get("status"))
        if STATUS_ORDER.get(str(after.get("health")), 0) > STATUS_ORDER.get(str(before.get("health")), 0):
            self.add("index_health_worse", "indices", name, self.oddity(name), path="indices/list.json", pointer="/indices", before=before.get("health"),
                     after=after.get("health"))

    def compare_index(self, name: str) -> None:
        """
        An index's aliases, settings and mapping.
        """

        path = f"indices/{safe_name(name)}.json"
        documents = self.documents(path)
        if documents is None:
            return
        before, after = documents
        for alias in sorted(set(before.get("aliases") or []) - set(after.get("aliases") or [])):
            self.add("alias_missing", "indices", name, path=path, key=alias, pointer="/aliases")
        self.by_key(before.get("settings") or {}, after.get("settings") or {},
                    missing=lambda key, old: self.add("settings_changed", "indices", name, self.upgrade(), path=path, key=key, pointer="/settings",
                                                      before=old, after=None),
                    changed=lambda key, old, new: self.add("settings_changed", "indices", name, self.upgrade(), path=path, key=key, pointer="/settings",
                                                           before=old, after=new),
                    added=lambda key, new: self.add("settings_changed", "indices", name, self.upgrade(), path=path, key=key, pointer="/settings",
                                                    before=None, after=new))
        if before.get("mapping_hash") != after.get("mapping_hash"):
            self.compare_mapping(name, before.get("mapping_hash"), after.get("mapping_hash"))

    def compare_mapping(self, name: str, before_hash: Any, after_hash: Any) -> None:
        """
        Field types changed (one finding each), else the mapping changed.
        """

        before_mapping = self.before.read(f"indices/mappings/{before_hash}.json") or {}
        after_mapping = self.after.read(f"indices/mappings/{after_hash}.json") or {}
        before_types, after_types = field_types(before_mapping), field_types(after_mapping)
        changed = sorted(field for field in set(before_types) & set(after_types) if before_types[field] != after_types[field])
        for field in changed:
            self.add("field_type_changed", "indices", name, path=f"indices/mappings/{after_hash}.json", key=field, before=before_types[field],
                     after=after_types[field])
        if not changed:
            added, removed = sorted(set(after_types) - set(before_types)), sorted(set(before_types) - set(after_types))
            message = ", ".join(part for part in (f"+{len(added)} fields" if added else "", f"-{len(removed)} fields" if removed else "") if part)
            self.add("mapping_changed", "indices", name, path=f"indices/mappings/{after_hash}.json",
                     message=message or changes_message(json_diff(before_mapping, after_mapping)), before=before_hash, after=after_hash,
                     details={"fields_added": added[:20], "fields_removed": removed[:20]})

    def compare_templates(self) -> None:
        """
        Composable, component and legacy templates: missing, changed.
        """

        templates = self.documents("indices/templates.json")
        if templates is None:
            return
        for kind in ("composable", "component", "legacy"):
            before, after = ((document.get(kind) or {}) for document in templates)
            if is_not_available(before) or is_not_available(after):
                continue
            self.by_key(before, after,
                        missing=lambda name, _old, kind=kind: self.add("template_missing", "indices", name, path="indices/templates.json", key=kind,
                                                                       pointer=f"/{kind}"),
                        changed=lambda name, old, new, kind=kind: self.add("template_changed", "indices", name, path="indices/templates.json", key=kind,
                                                                           pointer=f"/{kind}", message=changes_message(json_diff(old, new))))

    # ---- ISM ----

    def compare_ism(self) -> None:
        """
        Area rest_ism.
        """

        policies = self.documents("ism/policies.json")
        if policies is not None:
            self.by_key(policies[0].get("policies") or {}, policies[1].get("policies") or {},
                        missing=lambda policy_id, _old: self.add("ism_policy_missing", "ism", policy_id, path="ism/policies.json", pointer="/policies"),
                        changed=lambda policy_id, old, new: self.add(
                            "ism_policy_changed", "ism", policy_id, ["edited"] if old.get("last_updated_time") != new.get("last_updated_time") else [],
                            path="ism/policies.json", pointer=f"/policies/{policy_id}",
                            message=changes_message(json_diff({key: value for key, value in old.items() if key != "last_updated_time"},
                                                              {key: value for key, value in new.items() if key != "last_updated_time"}))))
        explain = self.documents("ism/explain.json")
        if explain is not None:
            before, after = ((document.get("indices") or {}) for document in explain)
            for name, entry in sorted(after.items()):
                if entry.get("failed") and not (before.get(name) or {}).get("failed"):
                    self.add("ism_index_failed", "ism", name, path="ism/explain.json", pointer=f"/indices/{name}", key=str(entry.get("action")),
                             message=str(entry.get("message") or "failed"))

    # ---- alerting ----

    def compare_alerting(self) -> None:
        """
        Area rest_alerting.
        """

        monitors = self.documents("alerting/monitors.json")
        if monitors is not None:
            before, after = ((document.get("monitors") or {}) for document in monitors)
            for monitor_id in sorted(before):
                name = str(before[monitor_id].get("name") or "")
                if monitor_id not in after:
                    self.add("monitor_missing", "alerting", monitor_id, path="alerting/monitors.json", name=name, pointer="/monitors")
                    continue
                if before[monitor_id].get("enabled") and not after[monitor_id].get("enabled"):
                    self.add("monitor_disabled", "alerting", monitor_id, path="alerting/monitors.json", name=name, pointer=f"/monitors/{monitor_id}/enabled")
                self.compare_monitor(monitor_id, name)
                self.compare_dry_run(monitor_id, name)
        channels = self.documents("alerting/channels.json")
        if channels is not None:
            before, after = ({channel.get("config_id"): channel.get("config") or {} for channel in document.get("channels") or []} for document in channels)
            self.by_key(before, after,
                        missing=lambda channel_id, old: self.add("notification_channel_missing", "alerting", str(channel_id), path="alerting/channels.json",
                                                                 name=str(old.get("name") or ""), pointer="/channels"),
                        changed=lambda channel_id, old, new: self.add("notification_channel_changed", "alerting", str(channel_id),
                                                                      path="alerting/channels.json", name=str(new.get("name") or ""), pointer="/channels",
                                                                      message=changes_message(json_diff(old, new))))

    def compare_monitor(self, monitor_id: str, name: str) -> None:
        """
        A monitor's definition (edited when its last_update_time changed).
        """

        path = f"alerting/monitors/{safe_name(monitor_id)}.json"
        documents = self.documents(path)
        if documents is None:
            return
        before, after = ({key: value for key, value in document.items() if key not in MONITOR_VOLATILE} for document in documents)
        changes = json_diff(before, after)
        if changes:
            edited = documents[0].get("last_update_time") != documents[1].get("last_update_time")
            self.add("monitor_changed", "alerting", monitor_id, ["edited"] if edited else [], path=path, name=name, message=changes_message(changes))

    def compare_dry_run(self, monitor_id: str, name: str) -> None:
        """
        A monitor's dry run at the anchor: a new error, triggers that flipped, other hit counts.
        """

        path = f"alerting/dry_runs/{safe_name(monitor_id)}.json"
        documents = self.documents(path)
        if documents is None:
            return
        before, after = documents
        step = {"period_end": after.get("period_end")}
        after_errors = dry_run_errors(after)
        if after_errors and not dry_run_errors(before):
            self.add("monitor_dry_run_error", "alerting", monitor_id, path=path, name=name, message=after_errors[0][:200], step_fields=step)
            return
        for trigger_id, trigger in sorted((after.get("triggers") or {}).items()):
            old = (before.get("triggers") or {}).get(trigger_id) or {}
            if old and old.get("triggered") != trigger.get("triggered"):
                self.add("monitor_trigger_changed", "alerting", monitor_id, path=path, name=name, key=str(trigger.get("name") or trigger_id),
                         before=old.get("triggered"), after=trigger.get("triggered"), step_fields=step)
        totals = [[item.get("total") for item in document.get("inputs") or []] for document in documents]
        if totals[0] != totals[1]:
            later = all(isinstance(old, int) and isinstance(new, int) and new >= old for old, new in zip(*totals))
            self.add("monitor_replay_count_changed", "alerting", monitor_id, ["late_data"] if later else [], path=path, name=name,
                     before=sum(value or 0 for value in totals[0]), after=sum(value or 0 for value in totals[1]), step_fields=step)

    # ---- security and Dashboards ----

    def compare_security(self) -> None:
        """
        Area rest_security: reserved entries changing with the version are expected.
        """

        for document, prefix in SECURITY_DOCUMENTS:
            path = f"security/{document}.json"
            documents = self.documents(path)
            if documents is None:
                continue

            def expected(entry: Any) -> dict[str, str]:
                reserved = isinstance(entry, dict) and (entry.get("reserved") or entry.get("static"))
                return {"severity": "info", "classification": "expected_upgrade_change"} if reserved and self.upgraded else {}

            self.by_key(documents[0], documents[1],
                        missing=lambda name, old, prefix=prefix, path=path, expected=expected: self.add(
                            f"{prefix}_missing", "security", name, path=path, pointer=f"/{name}", **expected(old)),
                        changed=lambda name, old, new, prefix=prefix, path=path, expected=expected: self.add(
                            f"{prefix}_changed", "security", name, path=path, pointer=f"/{name}", message=changes_message(json_diff(old, new)), **expected(old)))

    def compare_dashboards(self) -> None:
        """
        Area rest_dashboards: saved objects per tenant and type (a migration version changed by an upgrade is expected).
        """

        tenants = sorted(set((self.before.manifest.get("plan") or {}).get("tenants") or []) & set((self.after.manifest.get("plan") or {}).get("tenants") or []))
        for tenant in tenants:
            for object_type in SAVED_OBJECT_TYPES:
                path = f"dashboards/{safe_name(tenant)}/{object_type}.json"
                documents = self.documents(path)
                if documents is None:
                    continue
                before, after = ({item.get("id"): item for item in document.get("saved_objects") or []} for document in documents)
                step = {"object_type": object_type, "tenant": tenant}
                for object_id in sorted(before, key=str):
                    old, new = before[object_id], after.get(object_id)
                    if new is None:
                        self.add("saved_object_missing", "dashboards", str(object_id), path=path, key=object_type, name=str(old.get("title") or ""),
                                 step_fields=step)
                    elif json_diff(old, new):
                        migrated = old.get("migration_version") != new.get("migration_version") and self.upgraded
                        self.add("saved_object_changed", "dashboards", str(object_id), ["migrated"] if migrated else [], path=path, key=object_type,
                                 name=str(new.get("title") or ""), message=changes_message(json_diff(old, new)), step_fields=step)

    # ---- data and live ----

    def compare_data(self) -> None:
        """
        Area rest_data: the same anchored window on both sides, else a warning.
        """

        plans = self.documents("data/plan.json")
        if plans is None or plans[0].get("skipped") or plans[1].get("skipped"):
            return
        if plans[0].get("window") != plans[1].get("window"):
            self.ctx.warnings.append("The data windows differ (the after snapshot was not anchored at its baseline's anchor): data not compared")
            return
        anchor = int(plans[1]["window"]["end_ms"])
        field = plans[1].get("timestamp_field")
        existing = set((self.after.read("indices/list.json") or {}).get("names") or [])
        for index in sorted(set(plans[0].get("indices") or []) & set(plans[1].get("indices") or []) & existing):
            whole = self.documents(f"data/{safe_name(index)}/whole.json")
            if whole is not None and (whole[1].get("count") or 0) < (whole[0].get("count") or 0):
                self.add("doc_count_decreased", "data", index, path=f"data/{safe_name(index)}/whole.json", pointer="/count", before=whole[0].get("count"),
                         after=whole[1].get("count"), step_fields={"time_from": None, "time_to": str(anchor), "time_field": field})
            days = sorted(set(self.before.files(f"data/{safe_name(index)}")) & set(self.after.files(f"data/{safe_name(index)}")) - {"whole.json"})
            for day in days:
                self.compare_day(index, day, anchor, field)

    def compare_day(self, index: str, day: str, anchor: int, field: Any) -> None:
        """
        One day: the count (late data: an increase on a day ending in the last day before the anchor), then the
        fingerprints when the counts are equal.
        """

        path = f"data/{safe_name(index)}/{day}"
        documents = self.documents(path)
        if documents is None:
            return
        before, after = documents
        step = {"time_from": str(after.get("start_ms")), "time_to": str(after.get("end_ms")), "time_field": field}
        if before.get("count") == after.get("count"):
            self.compare_fingerprints(index, day[:-5], path, documents, step)
            return
        increase = (after.get("count") or 0) - (before.get("count") or 0)
        late = 0 < increase <= max(1.0, self.profile.threshold("late_data_tolerance") * (before.get("count") or 0)) and \
            int(after.get("end_ms") or 0) > anchor - DAY_MS
        self.add("daily_histogram_mismatch", "data", index, ["late_data"] if late else [], path=path, key=day[:-5], pointer="/count",
                 before=before.get("count"), after=after.get("count"), step_fields=step)

    def compare_fingerprints(self, index: str, day: str, path: str, documents: tuple[Any, Any], step: dict[str, Any]) -> None:  # pylint: disable= too-many-arguments, too-many-positional-arguments
        """
        A day with equal counts: the values of each fingerprint field.
        """

        before, after = documents
        for name, values in sorted((after.get("fingerprints") or {}).items()):
            old = ((before.get("fingerprints") or {}).get(name) or {}).get("values") or {}
            new = values.get("values") or {}
            differing = sorted(value for value in set(old) | set(new) if old.get(value) != new.get(value))
            if differing:
                self.add("fingerprint_changed", "data", index, path=path, key=f"{day} {name}", pointer="/fingerprints",
                         message=f"{len(differing)} values of {name} differ: {', '.join(differing[:5])}", step_fields=step)

    def compare_live(self) -> None:
        """
        Area rest_live: an index that received documents before receives none now; slower searches.
        """

        ratio, absolute = self.profile.threshold("latency_ratio"), self.profile.threshold("latency_absolute_ms")
        for name in sorted(set(self.before.files("live")) & set(self.after.files("live"))):
            documents = self.documents(f"live/{name}")
            if documents is None:
                continue
            before, after = documents
            index = str(after.get("index") or name[:-5])
            step = {"time_from": str(after.get("start_ms")), "time_to": str(after.get("end_ms")), "time_field": self.profile.timestamp_field}
            if (before.get("count") or 0) > 0 and after.get("count") == 0:
                self.add("live_ingestion_stopped", "live", index, path=f"live/{name}", pointer="/count", before=before.get("count"), after=0, step_fields=step)
            old, new = float(before.get("took") or 0), float(after.get("took") or 0)
            if new > old * ratio and new - old > absolute:
                self.add("query_latency_regression", "live", index, ["cold_cache"] if self.upgraded else [], path=f"live/{name}", pointer="/took",
                         before=int(old), after=int(new))

    # ---- routes ----

    def compare_routes(self) -> None:
        """
        Area rest_routes: a preflight check that passed before is not available now (an API removed: expected on an
        upgrade); an item captured before is refused now (401 / 403: an access lost).
        """

        outcomes = [(view.manifest.get("preflight") or {}).get("outcomes") or {} for view in (self.before, self.after)]
        expected = {} if self.upgraded else {"severity": "major", "classification": "unknown"}
        for check_id in sorted(outcomes[0]):
            if outcomes[0][check_id] == "passed" and outcomes[1].get(check_id) == "not_available":
                self.add("api_removed_by_upgrade", "preflight", check_id, message=f"OpenSearch {self.versions[1]}", **expected)
        before_errors = set((self.before.manifest.get("opensearch") or {}).get("capture_errors") or [])
        for path in sorted((self.after.manifest.get("opensearch") or {}).get("capture_errors") or []):
            error = (self.after.read(path) or {}).get("capture_error") or {}
            if path not in before_errors and self.before.read(path) is not None and error.get("status_code") in (401, 403):
                self.add("preflight_regression_candidate", "preflight", path, path=path, message=str(error.get("message") or "")[:200])


def dry_run_errors(run: dict[str, Any]) -> list[str]:
    """
    The errors of a stored dry run: the monitor's, its input's, its triggers'.
    """

    errors = [run.get("error"), run.get("input_error")] + [trigger.get("error") for trigger in (run.get("triggers") or {}).values()]
    return [str(error) for error in errors if error]
