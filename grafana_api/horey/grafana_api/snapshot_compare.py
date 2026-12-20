"""
Comparison of two snapshots, normally the baseline taken before an upgrade and a replay taken after it: prioritized
findings classified as regression, improvement, expected upgrade change, pre-existing problem, environment change or
unknown, and a verdict (PASS, WARN, FAIL). Items are matched by stable keys (uids, panel ids, refIds, variable names),
one dashboard at a time.

Files: <root>/comparisons/<before id>__<after id>/findings.json (every finding, full), summary.json (verdict, counts,
headlines, the top findings, the inputs, warnings) and report.md.
"""
# pylint: disable= too-many-lines

import dataclasses
import fnmatch
import json
import math
from typing import Any

from horey.h_logger import get_logger

from horey.grafana_api.snapshot import FORMAT_VERSION, STATUS_COMPLETE
from horey.grafana_api.snapshot_findings import (CATEGORIES, DATA_CATEGORIES, PROBLEM_CLASSIFICATIONS, SEVERITIES, Finding, count_findings, downgrade,
                                                 finalize_findings, new_finding, verdict)
from horey.grafana_api.snapshot_fingerprint import canonical_json, mask_volatile, series_key
from horey.grafana_api.snapshot_health import AUTO_MIGRATED_PANEL_TYPES, SnapshotView
from horey.grafana_api.snapshot_report import comparison_report, headlines
from horey.grafana_api.snapshot_storage import SnapshotStorage, dumps, safe_name
from horey.grafana_api.time_utils import parse_iso

logger = get_logger()

# Metrics retention rollups per data source type: (period from, period to, age in seconds after which data of such
# periods is aggregated more coarsely). CloudWatch: periods under 60 s for 3 h, 60 s for 15 days, 300 s for 63 days,
# 1 h for 455 days.
RETENTION_ROLLUPS: dict[str, tuple[tuple[float, float, int], ...]] = {
    "cloudwatch": ((0, 60, 3 * 3600), (60, 300, 15 * 86400), (300, 3600, 63 * 86400), (3600, math.inf, 455 * 86400))}
# Dashboard model keys compared elsewhere (panels, variables, schemaVersion) or that every save changes.
DASHBOARD_MODEL_IGNORED = ("panels", "templating", "id", "version", "iteration", "schemaVersion")
RETENTION_CATEGORIES = ("values_changed", "row_count_changed", "tiny_numeric_differences")
STATS_KEYS = ("count", "null_count", "non_finite_count", "min", "max", "sum", "avg", "first", "last")
MAX_DIFF_CHANGES = 200
MAX_TOP_FINDINGS = 20


class SnapshotFormatError(ValueError):
    """
    A snapshot of an incompatible format version.
    """


@dataclasses.dataclass
class CompareOptions:  # pylint: disable= too-many-instance-attributes
    """
    How two snapshots are compared. ignore_paths are glob patterns over the finding paths, e.g.
    "dashboards/*/panels/*/options.legend.*" or "datasources/*/jsonData.timeInterval"; suppressions are finding ids.
    """

    tolerance_relative: float = 1e-9
    tolerance_absolute: float = 1e-9
    mask: bool = True
    mask_patterns: list[str] = dataclasses.field(default_factory=list)
    ignore_paths: list[str] = dataclasses.field(default_factory=list)
    suppressions: list[str] = dataclasses.field(default_factory=list)
    severity_overrides: dict[str, str] = dataclasses.field(default_factory=dict)
    intended_edition_change: bool = False
    late_data_minutes: float = 30
    duration_factor: float = 3
    duration_min_ms: int = 2000

    def validate(self) -> None:
        """
        Raise ValueError on an invalid option.

        :return:
        """

        for name in ("tolerance_relative", "tolerance_absolute", "late_data_minutes", "duration_factor", "duration_min_ms"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a number >= 0, got {value!r}")
        unknown = {category: severity for category, severity in self.severity_overrides.items() if category not in CATEGORIES or severity not in SEVERITIES}
        if unknown:
            raise ValueError(f"Invalid severity_overrides {unknown}: categories of the table, severities {SEVERITIES}")

    def to_dict(self) -> dict[str, Any]:
        """
        The options as a JSON dict.

        :return:
        """

        return dataclasses.asdict(self)


@dataclasses.dataclass
class Comparison:  # pylint: disable= too-many-instance-attributes
    """
    The result of a comparison.
    """

    id: str
    verdict: str
    findings: list[Finding]
    summary: dict[str, Any]
    paths: dict[str, str]
    warnings: list[str]
    partial: bool


def check_format(manifest: dict[str, Any]) -> None:
    """
    Refuse a snapshot of another major format version; earlier minor versions are supported.

    :param manifest:
    :return:
    """

    version = str(manifest.get("format_version") or "0.0.0")
    major = FORMAT_VERSION.split(".", maxsplit=1)[0]
    if version.split(".", maxsplit=1)[0] != major:
        raise SnapshotFormatError(f"Snapshot {manifest.get('snapshot_id')} has format version {version}, this horey.grafana_api reads "
                                  f"{major}.x: take the snapshots again with the same horey.grafana_api version")


def values_equal(before: Any, after: Any) -> bool:
    """
    JSON leaves: numbers numerically (1 == 1.0), booleans strictly, the rest by value.

    :param before:
    :param after:
    :return:
    """

    if isinstance(before, bool) or isinstance(after, bool):
        return isinstance(before, bool) and isinstance(after, bool) and before == after
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        return before == after
    return type(before) is type(after) and before == after


def json_diff(before: Any, after: Any, path: str = "", changes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """
    The changed leaves of two JSON values: dict keys by name, lists by position.

    :param before:
    :param after:
    :param path: dotted path of the values, lists as [index]
    :param changes: appended to
    :return: [{"path", "before", "after", "change": "added", "removed" or "changed"}], at most MAX_DIFF_CHANGES
    """

    changes = [] if changes is None else changes
    if len(changes) >= MAX_DIFF_CHANGES:
        return changes
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after), key=str):
            child = f"{path}.{key}" if path else str(key)
            if key not in before:
                changes.append({"path": child, "before": None, "after": after[key], "change": "added"})
            elif key not in after:
                changes.append({"path": child, "before": before[key], "after": None, "change": "removed"})
            else:
                json_diff(before[key], after[key], child, changes)
        return changes
    if isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                changes.append({"path": child, "before": None, "after": after[index], "change": "added"})
            elif index >= len(after):
                changes.append({"path": child, "before": before[index], "after": None, "change": "removed"})
            else:
                json_diff(before[index], after[index], child, changes)
        return changes
    if not values_equal(before, after):
        changes.append({"path": path or "$", "before": before, "after": after, "change": "changed"})
    return changes[:MAX_DIFF_CHANGES]


def changes_message(changes: list[dict[str, Any]], limit: int = 5) -> str:
    """
    The changed paths, shortened to three levels: equal changes give equal messages (grouping).

    :param changes:
    :param limit:
    :return:
    """

    paths = sorted({".".join(str(change["path"]).split(".")[:3]) for change in changes})
    return ", ".join(paths[:limit]) + (f" and {len(paths) - limit} more" if len(paths) > limit else "")


def to_milliseconds(iso: Any) -> int | None:
    """
    Epoch milliseconds of an ISO 8601 time.

    :param iso:
    :return:
    """

    parsed = parse_iso(str(iso)) if iso else None
    return round(parsed.timestamp() * 1000) if parsed else None


@dataclasses.dataclass
class _PanelPair:  # pylint: disable= too-many-instance-attributes
    """
    One panel on both sides.
    """

    uid: str
    key: str
    before: dict[str, Any]
    after: dict[str, Any]
    before_panel: dict[str, Any]
    after_panel: dict[str, Any]
    edited: bool
    findings: list[Finding] = dataclasses.field(default_factory=list)


class SnapshotComparator:
    """
    Compares two snapshots of a storage.
    """

    def __init__(self, storage: SnapshotStorage | None = None) -> None:
        self.storage = storage or SnapshotStorage()

    def compare(self, before_id: str, after_id: str, options: CompareOptions | None = None) -> Comparison:
        """
        Compare two snapshots and write the comparison files (overwriting an earlier comparison of the pair). The same
        pair compared again gives the same findings with the same ids.

        :param before_id: normally the baseline
        :param after_id: normally a replay of it (baseline_id=before_id)
        :param options:
        :return:
        """

        options = options or CompareOptions()
        options.validate()
        before = self.storage.load_manifest(before_id, "before snapshot")
        after = self.storage.load_manifest(after_id, "after snapshot")
        for manifest in (before, after):
            check_format(manifest)
        run = _ComparisonRun(self.storage, before, after, options)
        comparison = run.execute()
        logger.info(f"Compared {before_id} with {after_id}: {comparison.verdict}, {len(comparison.findings)} findings")
        return comparison

    def load(self, comparison_id: str) -> Comparison:
        """
        A stored comparison.

        :param comparison_id: <before id>__<after id>
        :return:
        """

        summary = json.loads(self.storage.read_comparison_file(comparison_id, "summary.json"))
        findings = [Finding.from_dict(item) for item in json.loads(self.storage.read_comparison_file(comparison_id, "findings.json")).get("findings") or []]
        path = self.storage.comparison_path(comparison_id)
        return Comparison(comparison_id, summary["verdict"], findings, summary, {name: str(path / name) for name in ("findings.json", "summary.json", "report.md")},
                          summary.get("warnings") or [], bool(summary.get("partial")))


class _ComparisonRun:  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    One comparison.
    """

    def __init__(self, storage: SnapshotStorage, before: dict[str, Any], after: dict[str, Any], options: CompareOptions) -> None:
        self.storage = storage
        self.options = options
        self.before = SnapshotView(storage, before["snapshot_id"], before)
        self.after = SnapshotView(storage, after["snapshot_id"], after)
        self.findings: list[Finding] = []
        self.warnings: list[str] = []
        self.partial = False
        self.baseline_matches = after.get("baseline_snapshot_id") == before.get("snapshot_id")
        self.horey_versions = (str(before.get("horey_grafana_api_version")), str(after.get("horey_grafana_api_version")))
        self.changed_datasources: set[str] = set()
        self.changed_plugins: set[str] = set()
        self.plugins_with_problems: set[str] = set()
        self.before_captured = to_milliseconds(before.get("created"))
        self.after_captured = to_milliseconds(after.get("created"))

    def both_have(self, relative_path: str) -> bool:
        """
        Whether both snapshots captured a file without a capture error: what an incomplete snapshot did not capture
        is not compared.

        :param relative_path:
        :return:
        """

        documents = [view.read(relative_path) for view in (self.before, self.after)]
        return all(isinstance(document, dict) and not document.get("capture_error") for document in documents)

    def mask(self, text: Any) -> str:
        """
        A text as compared: volatile values masked (unless masking is off).

        :param text:
        :return:
        """

        return mask_volatile(text, self.options.mask_patterns) if self.options.mask else str(text or "")

    def add(self, finding: Finding) -> Finding:
        """
        Keep a finding.

        :param finding:
        :return:
        """

        self.findings.append(finding)
        return finding

    # The run.

    def execute(self) -> Comparison:
        """
        Check the inputs, compare every area, apply ignore rules, suppressions and severity overrides, group, write.

        :return:
        """

        self.check_inputs()
        self.compare_server()
        self.compare_plugins()
        self.compare_datasources()
        self.compare_folders()
        self.compare_library_panels()
        listed = [(self.before.manifest.get("plan") or {}).get("dashboards"), (self.after.manifest.get("plan") or {}).get("dashboards")]
        if all(dashboards is not None for dashboards in listed):
            for uid in sorted(set(self.before.dashboards) | set(self.after.dashboards)):
                self.compare_dashboard(uid)
        else:
            self.warnings.append("The dashboards were not listed in one of the snapshots (it is incomplete): dashboards not compared")
        self.compare_alerting()
        self.compare_plugin_versions()
        raw = [finding for finding in self.findings if not self.ignored(finding)]
        for finding in raw:
            if finding.category in self.options.severity_overrides:
                finding.severity = self.options.severity_overrides[finding.category]
        findings = finalize_findings(raw)
        suppressed = [finding.id for finding in findings if finding.id in set(self.options.suppressions)]
        findings = [finding for finding in findings if finding.id not in set(self.options.suppressions)]
        return self.write(findings, suppressed)

    def check_inputs(self) -> None:
        """
        Both complete, the same server, the after snapshot a replay of the before one, the same horey version, the
        files unchanged.

        :return:
        """

        for side, view in (("before", self.before), ("after", self.after)):
            if view.manifest.get("status") != STATUS_COMPLETE:
                self.partial = True
                self.warnings.append(f"The {side} snapshot {view.id} is {view.manifest.get('status')}: the comparison is partial")
            elif view.manifest.get("files"):
                problems = self.storage.verify(view.id, view.manifest)
                if problems:
                    self.partial = True
                    self.warnings.append(f"The {side} snapshot {view.id} has corrupted or modified files: {problems[:10]}")
        if self.before.manifest.get("server_key") != self.after.manifest.get("server_key"):
            self.warnings.append(f"The snapshots are of different servers: {self.before.manifest.get('server_key')} and "
                                 f"{self.after.manifest.get('server_key')}")
        if not self.baseline_matches:
            self.warnings.append(f"The after snapshot is not a replay of the before one (its baseline is {self.after.manifest.get('baseline_snapshot_id')}): "
                                 f"windows and variable values may differ, data findings are classified unknown")
        if self.horey_versions[0] != self.horey_versions[1]:
            self.warnings.append(f"The snapshots were taken with different horey.grafana_api versions: {self.horey_versions[0]} and {self.horey_versions[1]}")

    def ignored(self, finding: Finding) -> bool:
        """
        Whether the user's ignore paths drop a finding; a definition finding loses only its ignored changes.

        :param finding:
        :return:
        """

        patterns = self.options.ignore_paths
        if not patterns:
            return False
        if any(fnmatch.fnmatchcase(finding.path, pattern) for pattern in patterns):
            return True
        changes = finding.details.get("changes")
        if isinstance(changes, list) and changes:
            kept = [change for change in changes if not any(fnmatch.fnmatchcase(f"{finding.path}/{change['path']}", pattern) for pattern in patterns)]
            if not kept:
                return True
            if len(kept) != len(changes):
                finding.details["changes"] = kept
                finding.details["ignored_changes"] = len(changes) - len(kept)
        return False

    def write(self, findings: list[Finding], suppressed: list[str]) -> Comparison:
        """
        findings.json, summary.json, report.md.

        :param findings:
        :param suppressed:
        :return:
        """

        comparison_id = self.storage.comparison_id(self.before.id, self.after.id)
        result = verdict(findings, self.partial)
        counts = count_findings(findings)
        summary = {"comparison_id": comparison_id, "verdict": result, "partial": self.partial, "counts": counts, "headlines": headlines(findings),
                   "top_findings": [finding.to_compact() for finding in findings if finding.classification not in ("pre_existing", "improvement")][:MAX_TOP_FINDINGS],
                   "inputs": {side: self.side_summary(view) for side, view in (("before", self.before), ("after", self.after))} | {"windows": self.windows_summary()},
                   "warnings": self.warnings, "suppressed": suppressed, "parameters": self.options.to_dict()}
        self.storage.write_comparison_file(comparison_id, "findings.json", dumps({"comparison_id": comparison_id, "findings": [finding.to_full() for finding in findings]}))
        self.storage.write_comparison_file(comparison_id, "summary.json", dumps(summary))
        self.storage.write_comparison_file(comparison_id, "report.md", comparison_report(summary, findings))
        path = self.storage.comparison_path(comparison_id)
        return Comparison(comparison_id, result, findings, summary, {name: str(path / name) for name in ("findings.json", "summary.json", "report.md")},
                          self.warnings, self.partial)

    @staticmethod
    def side_summary(view: SnapshotView) -> dict[str, Any]:
        """
        A snapshot in the comparison's inputs.

        :param view:
        :return:
        """

        manifest = view.manifest
        return {"snapshot_id": view.id, "label": manifest.get("label"), "created": manifest.get("created"), "status": manifest.get("status"),
                "grafana_version": (manifest.get("grafana") or {}).get("version"), "edition": (manifest.get("grafana") or {}).get("edition"),
                "horey_grafana_api_version": manifest.get("horey_grafana_api_version"), "anchor": manifest.get("anchor"),
                "baseline_snapshot_id": manifest.get("baseline_snapshot_id"), "server_key": manifest.get("server_key"), "counts": manifest.get("counts"),
                "context": manifest.get("context") or {}}

    def windows_summary(self) -> dict[str, Any]:
        """
        The anchors and whether the windows were replayed.

        :return:
        """

        return {"before_anchor": self.before.manifest.get("anchor"), "after_anchor": self.after.manifest.get("anchor"),
                "replayed": self.baseline_matches and self.before.manifest.get("anchor_ms") == self.after.manifest.get("anchor_ms")}

    # Server, plugins, data sources, folders, library panels.

    def compare_server(self) -> None:
        """
        Version, commit, edition, database, allowlisted settings, feature toggles.

        :return:
        """

        before, after = self.before.manifest.get("grafana") or {}, self.after.manifest.get("grafana") or {}
        if (before.get("version"), before.get("commit")) != (after.get("version"), after.get("commit")):
            self.add(new_finding("server_version_changed", {"item": "server"}, before=before.get("version"), after=after.get("version"),
                                 details={"commit": {"before": before.get("commit"), "after": after.get("commit")}}, path="server/version"))
        if before.get("edition") != after.get("edition") and before.get("edition") and after.get("edition"):
            self.add(new_finding("server_edition_changed", {"item": "server"}, {"intended"} if self.options.intended_edition_change else set(),
                                 before=before.get("edition"), after=after.get("edition"), path="server/edition"))
        if after.get("database") not in (None, "ok"):
            self.add(new_finding("server_database_unhealthy", {"item": "server"}, {"already_unhealthy"} if before.get("database") not in (None, "ok") else set(),
                                 before=before.get("database"), after=after.get("database"), message=f"database {after.get('database')}", path="server/database"))
        before_settings, after_settings = self.before.read("server/settings.json", {}) or {}, self.after.read("server/settings.json", {}) or {}
        for key in sorted((set(before_settings) | set(after_settings)) - {"capture_error"}) if self.both_have("server/settings.json") else []:
            if not values_equal(before_settings.get(key), after_settings.get(key)):
                self.add(new_finding("server_setting_changed", {"item": key}, before=before_settings.get(key), after=after_settings.get(key),
                                     message=key, path=f"server/settings/{key}"))
        before_toggles = set((self.before.read("server/feature_toggles.json", {}) or {}).get("enabled") or [])
        after_toggles = set((self.after.read("server/feature_toggles.json", {}) or {}).get("enabled") or [])
        if before_toggles != after_toggles and self.both_have("server/feature_toggles.json"):
            enabled, disabled = sorted(after_toggles - before_toggles), sorted(before_toggles - after_toggles)
            self.add(new_finding("feature_toggle_changed", {"item": "feature_toggles"}, message=f"{len(enabled)} enabled, {len(disabled)} disabled",
                                 details={"enabled": enabled, "disabled": disabled}, before=len(before_toggles), after=len(after_toggles), path="server/feature_toggles"))

    def used_plugins(self, view: SnapshotView) -> set[str]:
        """
        The plugin ids panels and data sources use.

        :param view:
        :return:
        """

        used = {str(datasource.get("type")) for datasource in view.datasources.values()}
        for uid in view.dashboards:
            used |= {str((panel.get("model") or {}).get("type")) for panel in view.panels(uid).values()}
        return used

    def compare_plugins(self) -> None:
        """
        Plugins added, removed, disabled, with another signature; version changes come at the end (they depend on
        the other findings).

        :return:
        """

        before, after = self.before.plugins, self.after.plugins
        if not before or not after:
            return
        used = self.used_plugins(self.before) | self.used_plugins(self.after)
        for plugin_id in sorted(set(before) | set(after)):
            old, new = before.get(plugin_id), after.get(plugin_id)
            location, path = {"plugin_id": plugin_id}, f"plugins/{plugin_id}"
            if new is None:
                self.add(new_finding("plugin_removed", location, {"used"} if plugin_id in used else set(), before=(old or {}).get("version"), path=path))
            elif old is None:
                self.add(new_finding("plugin_added", location, after=new.get("version"), path=path))
            else:
                if old.get("enabled") and not new.get("enabled"):
                    self.add(new_finding("plugin_disabled", location, {"used"} if plugin_id in used else set(), path=path))
                if old.get("signature") != new.get("signature") and not new.get("core"):
                    self.add(new_finding("plugin_signature_changed", location, before=old.get("signature"), after=new.get("signature"), path=path))
                if old.get("version") != new.get("version"):
                    self.changed_plugins.add(plugin_id)

    def compare_plugin_versions(self) -> None:
        """
        plugin_version_changed, minor when panels using the plugin have problems.

        :return:
        """

        for plugin_id in sorted(self.changed_plugins):
            old, new = self.before.plugins[plugin_id], self.after.plugins[plugin_id]
            conditions = {"used_by_panels_with_findings"} if plugin_id in self.plugins_with_problems else set()
            self.add(new_finding("plugin_version_changed", {"plugin_id": plugin_id}, conditions, before=old.get("version"), after=new.get("version"),
                                 details={"core": new.get("core")}, path=f"plugins/{plugin_id}"))

    def compare_datasources(self) -> None:
        """
        Data sources missing, added, renamed, with other settings, with a degraded or restored health.

        :return:
        """

        before, after = self.before.datasources, self.after.datasources
        if not self.both_have("datasources/list.json"):
            return
        for uid in sorted(set(before) | set(after)):
            old, new = before.get(uid), after.get(uid)
            location = {"datasource_uid": uid, "datasource_name": (new or old or {}).get("name"), "datasource_type": (new or old or {}).get("type")}
            path = f"datasources/{uid}"
            if new is None:
                self.add(new_finding("datasource_missing", location, before=(old or {}).get("name"), path=path))
                continue
            if old is None:
                self.add(new_finding("datasource_added", location, after=new.get("name"), path=path))
                continue
            if old.get("name") != new.get("name"):
                self.add(new_finding("datasource_renamed", location, before=old.get("name"), after=new.get("name"), path=path))
            changes = json_diff({key: value for key, value in old.items() if key not in ("name", "version")},
                                {key: value for key, value in new.items() if key not in ("name", "version")})
            if changes:
                self.changed_datasources.add(uid)
                self.add(new_finding("datasource_settings_changed", location, set() if old.get("version") != new.get("version") else {"version_unchanged"},
                                     message=changes_message(changes), details={"changes": changes, "version": {"before": old.get("version"), "after": new.get("version")}},
                                     path=path))
            self.compare_datasource_health(uid, location)

    def compare_datasource_health(self, uid: str, location: dict[str, Any]) -> None:
        """
        Health OK before and failing after, failing on both sides, or recovered.

        :param uid:
        :param location:
        :return:
        """

        path = f"datasources/{safe_name(uid)}/health.json"
        old, new = self.before.read(path, {}) or {}, self.after.read(path, {}) or {}
        if old.get("capture_error") or new.get("capture_error") or "NOT_SUPPORTED" in (old.get("status"), new.get("status")):
            return
        old_ok, new_ok = old.get("status") in (None, "OK"), new.get("status") in (None, "OK")
        evidence = [{"side": "before", "snapshot_id": self.before.id, "path": path, "pointer": ""}, {"side": "after", "snapshot_id": self.after.id, "path": path, "pointer": ""}]
        if not new_ok:
            self.add(new_finding("datasource_health_degraded", location, set() if old_ok else {"already_failing"}, before=old.get("status") if old_ok else old.get("message"),
                                 after=new.get("message"), message=self.mask(new.get("message")), evidence=evidence, path=f"datasources/{uid}/health"))
        elif not old_ok:
            self.add(new_finding("datasource_health_restored", location, before=old.get("message"), after=new.get("status"), evidence=evidence,
                                 path=f"datasources/{uid}/health"))

    def compare_folders(self) -> None:
        """
        Folders missing, renamed, added.

        :return:
        """

        before, after = self.before.folders, self.after.folders
        if not self.both_have("folders.json"):
            return
        for uid in sorted(set(before) | set(after)):
            old, new = before.get(uid), after.get(uid)
            location = {"folder_uid": uid, "folder_title": (new or old or {}).get("title"), "item": (new or old or {}).get("title") or uid}
            if new is None:
                self.add(new_finding("folder_missing", location, path=f"folders/{uid}"))
            elif old is None:
                self.add(new_finding("folder_added", location, path=f"folders/{uid}"))
            elif old.get("title") != new.get("title"):
                self.add(new_finding("folder_renamed", location, before=old.get("title"), after=new.get("title"), path=f"folders/{uid}"))

    def compare_library_panels(self) -> None:
        """
        Library panels missing (or failing to load), changed, added.

        :return:
        """

        names = sorted(set(self.before.files("library_panels")) | set(self.after.files("library_panels")))
        if self.partial:
            # An incomplete snapshot may not have fetched every library panel yet: compare only those on both sides.
            names = sorted(set(self.before.files("library_panels")) & set(self.after.files("library_panels")))
        for name in names:
            old, new = self.before.read(f"library_panels/{name}"), self.after.read(f"library_panels/{name}")
            uid = (new or old or {}).get("uid") or name[:-5]
            location = {"library_panel_uid": uid, "item": (new or old or {}).get("name") or uid}
            path = f"library_panels/{uid}"
            if old is None:
                self.add(new_finding("library_panel_added", location, path=path))
            elif new is None or (new.get("capture_error") and not old.get("capture_error")):
                self.add(new_finding("library_panel_missing", location, message=((new or {}).get("capture_error") or {}).get("message_masked") or "", path=path))
            elif not old.get("capture_error") and not new.get("capture_error"):
                changes = json_diff(old.get("model") or {}, new.get("model") or {})
                if changes:
                    self.add(new_finding("library_panel_changed", location, {"edited"} if old.get("version") != new.get("version") else set(),
                                         message=changes_message(changes), details={"changes": changes}, before=old.get("version"), after=new.get("version"), path=path))

    # Dashboards.

    def compare_dashboard(self, uid: str) -> None:
        """
        One dashboard: presence, edits, definition, panels, variables, data, live check.

        :param uid:
        :return:
        """

        old, new = self.before.dashboards.get(uid), self.after.dashboards.get(uid)
        location = self.after.location(uid) if new else self.before.location(uid)
        path = f"dashboards/{uid}"
        if old is None or (old.get("state") == "missing"):
            if new is not None and new.get("state") not in ("missing",):
                self.add(new_finding("dashboard_added", location, path=path))
            return
        if new is None or new.get("state") == "missing":
            self.add(new_finding("dashboard_missing", location, before=old.get("title"), path=path))
            return
        if "pending" in (old.get("state"), new.get("state")):
            self.warnings.append(f"Dashboard {uid} was not captured in the {'before' if old.get('state') == 'pending' else 'after'} snapshot "
                                 f"(it is incomplete): not compared")
            return
        if new.get("state") == "error" or old.get("state") == "error":
            self.compare_dashboard_errors(uid, old, new, location)
            return
        before_meta = self.before.read(f"{self.before.base(uid)}/meta.json", {}) or {}
        after_meta = self.after.read(f"{self.after.base(uid)}/meta.json", {}) or {}
        edited = str(before_meta.get("version")) != str(after_meta.get("version"))
        conditions = {"edited"} if edited else set()
        if edited:
            self.add(new_finding("dashboard_edited_between_snapshots", location, before=before_meta.get("version"), after=after_meta.get("version"),
                                 details={"updated": {"before": (before_meta.get("meta") or {}).get("updated"), "after": (after_meta.get("meta") or {}).get("updated")},
                                          "updated_by": {"before": (before_meta.get("meta") or {}).get("updatedBy"), "after": (after_meta.get("meta") or {}).get("updatedBy")}},
                                 path=f"{path}/version"))
        for side, meta in (("before", before_meta), ("after", after_meta)):
            versions = (meta.get("capture") or {}).get("versions_seen") or []
            if (meta.get("capture") or {}).get("changed_during_snapshot"):
                self.add(new_finding("dashboard_changed_during_snapshot", location, before=versions[0] if versions else None, after=versions[-1] if versions else None,
                                     message=side, path=f"{path}/{side}"))
        if before_meta.get("title") != after_meta.get("title"):
            self.add(new_finding("dashboard_renamed", location, conditions, before=before_meta.get("title"), after=after_meta.get("title"), path=f"{path}/title"))
        migrated = before_meta.get("schema_version") != after_meta.get("schema_version")
        if migrated:
            self.add(new_finding("dashboard_schema_migrated", location, conditions, before=before_meta.get("schema_version"), after=after_meta.get("schema_version"),
                                 path=f"{path}/schemaVersion"))
        self.compare_dashboard_model(uid, location, edited, migrated)
        self.compare_panels(uid, edited, migrated)
        self.compare_variables(uid, edited)

    def compare_dashboard_errors(self, uid: str, old: dict[str, Any], new: dict[str, Any], location: dict[str, Any]) -> None:
        """
        A dashboard that could not be captured on one side or both.

        :param uid:
        :param old:
        :param new:
        :param location:
        :return:
        """

        def message(view: SnapshotView) -> str:
            return self.mask(((view.read(f"{view.base(uid)}/meta.json", {}) or {}).get("capture_error") or {}).get("message"))

        if new.get("state") == "error" and old.get("state") == "error":
            if message(self.before) == message(self.after):
                self.add(new_finding("dashboard_capture_error_persists", location, message=message(self.after), path=f"dashboards/{uid}"))
                return
        if new.get("state") == "error":
            self.add(new_finding("dashboard_capture_error_new", location, message=message(self.after), path=f"dashboards/{uid}"))

    def compare_dashboard_model(self, uid: str, location: dict[str, Any], edited: bool, migrated: bool) -> None:
        """
        The dashboard model without panels and variables.

        :param uid:
        :param location:
        :param edited:
        :param migrated:
        :return:
        """

        old = self.before.read(f"{self.before.base(uid)}/model.json", {}) or {}
        new = self.after.read(f"{self.after.base(uid)}/model.json", {}) or {}
        changes = json_diff({key: value for key, value in old.items() if key not in DASHBOARD_MODEL_IGNORED},
                            {key: value for key, value in new.items() if key not in DASHBOARD_MODEL_IGNORED})
        if changes:
            conditions = {"edited"} if edited else {"migration"} if migrated else set()
            self.add(new_finding("dashboard_definition_changed", location, conditions, message=changes_message(changes), details={"changes": changes},
                                 evidence=self.evidence(f"{self.before.base(uid)}/model.json", f"{self.after.base(uid)}/model.json", ""),
                                 path=f"dashboards/{uid}/model"))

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

    def compare_panels(self, uid: str, edited: bool, migrated: bool) -> None:
        """
        Panels missing, added, migrated, with a missing plugin, with another definition; then their data.

        :param uid:
        :param edited:
        :param migrated:
        :return:
        """

        before_panels, after_panels = self.before.panels(uid), self.after.panels(uid)
        conditions = {"edited"} if edited else set()
        for key in sorted(set(before_panels) | set(after_panels), key=lambda item: (len(item), item)):
            old, new = before_panels.get(key), after_panels.get(key)
            location = self.after.location(uid, new or old)
            path = f"dashboards/{uid}/panels/{key}"
            if new is None:
                self.add(new_finding("panel_missing", location, conditions, before=(old or {}).get("model", {}).get("type"), path=path))
                continue
            if old is None:
                self.add(new_finding("panel_added", location, conditions, after=new.get("model", {}).get("type"), path=path))
                continue
            self.compare_panel_definition(uid, key, old, new, edited, migrated)
            self.compare_panel_data(_PanelPair(uid, key, self.before.read(f"{self.before.base(uid)}/data/{safe_name(key)}.json"),
                                               self.after.read(f"{self.after.base(uid)}/data/{safe_name(key)}.json"), old, new, edited))

    def compare_panel_definition(self, uid: str, key: str, old: dict[str, Any], new: dict[str, Any], edited: bool, migrated: bool) -> None:  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
        """
        A panel's type, plugin and definition.

        :param uid:
        :param key:
        :param old: normalized panel
        :param new:
        :param edited:
        :param migrated:
        :return:
        """

        location = self.after.location(uid, new)
        path = f"dashboards/{uid}/panels/{key}"
        old_model, new_model = old.get("model") or {}, new.get("model") or {}
        conditions = {"edited"} if edited else set()
        old_type, new_type = str(old_model.get("type") or ""), str(new_model.get("type") or "")
        if old_type != new_type:
            self.add(new_finding("panel_type_changed", {**location, "plugin_id": new_type}, conditions, before=old_type, after=new_type,
                                 details={"plugin_versions": {"before": old_model.get("pluginVersion"), "after": new_model.get("pluginVersion")}}, path=f"{path}/type"))
        if new_type and new_type != "row" and self.after.plugins and new_type not in self.after.plugins and new_type not in AUTO_MIGRATED_PANEL_TYPES:
            already = bool(self.before.plugins) and new_type not in self.before.plugins
            self.add(new_finding("panel_plugin_missing", {**location, "plugin_id": new_type}, {"already_missing"} if already else set(),
                                 before=(self.before.plugins.get(old_type) or {}).get("version"), message=new_type, path=f"{path}/plugin"))
        if old.get("definition_hash") == new.get("definition_hash"):
            return
        changes = json_diff({key_: value for key_, value in old_model.items() if key_ not in ("gridPos", "type", "panel_ids")},
                            {key_: value for key_, value in new_model.items() if key_ not in ("gridPos", "type", "panel_ids")})
        if not changes:
            return
        plugin_migration = old_model.get("pluginVersion") != new_model.get("pluginVersion") or all(change["path"] == "pluginVersion" for change in changes)
        conditions = {"edited"} if edited else {"migration"} if (plugin_migration or migrated or old_type != new_type) else set()
        self.add(new_finding("panel_definition_changed", location, conditions, message=changes_message(changes), details={"changes": changes},
                             evidence=self.evidence(f"{self.before.base(uid)}/panels/{safe_name(key)}.json", f"{self.after.base(uid)}/panels/{safe_name(key)}.json", "/model"),
                             path=path))

    def compare_variables(self, uid: str, edited: bool) -> None:  # pylint: disable= too-many-locals
        """
        Variables: definition, options, validity, resolution errors, and in a replay how they resolve now compared to
        the baseline values the panels used.

        :param uid:
        :param edited:
        :return:
        """

        before, after = self.before.variables(uid), self.after.variables(uid)
        for name in sorted(set(before) | set(after)):
            old, new = before.get(name), after.get(name)
            if old is None or new is None:
                continue
            location = self.after.location(uid, variable=name)
            path = f"dashboards/{uid}/variables/{name}"
            file_path = f"{self.after.base(uid)}/variables/{safe_name(name)}.json"
            evidence = self.evidence(f"{self.before.base(uid)}/variables/{safe_name(name)}.json", file_path, "")
            changes = json_diff(old.get("definition") or {}, new.get("definition") or {})
            if changes:
                self.add(new_finding("variable_definition_changed", location, {"edited"} if edited else set(), message=changes_message(changes),
                                     details={"changes": changes}, evidence=evidence, path=path))
            old_options, new_options = old.get("options") or {}, new.get("options") or {}
            now_invalid = old.get("current_is_valid") is not False and new.get("current_is_valid") is False
            if old_options.get("hash") and new_options.get("hash") and old_options["hash"] != new_options["hash"]:
                old_values = {item.get("value") for item in old_options.get("values") or []}
                new_values = {item.get("value") for item in new_options.get("values") or []}
                self.add(new_finding("variable_options_changed", location, {"current_now_invalid"} if now_invalid else set(), message=name, before=old_options.get("count"),
                                     after=new_options.get("count"), details={"added": sorted(map(str, new_values - old_values))[:50],
                                                                              "removed": sorted(map(str, old_values - new_values))[:50]},
                                     evidence=evidence, path=f"{path}/options"))
            self.compare_variable_state(location, path, old, new, evidence)

    def compare_variable_state(self, location: dict[str, Any], path: str, old: dict[str, Any], new: dict[str, Any], evidence: list[dict[str, Any]]) -> None:  # pylint: disable= too-many-arguments, too-many-positional-arguments
        """
        A variable's validity, resolution errors and (replays) resolution change.

        :param location:
        :param path:
        :param old:
        :param new:
        :param evidence:
        :return:
        """

        name = str(location.get("variable"))
        common = {"evidence": evidence, "step_fields": {}}
        old_valid, new_valid = old.get("current_is_valid"), new.get("current_is_valid")
        if old_valid is not False and new_valid is False:
            self.add(new_finding("variable_now_invalid", location, message=name, after=new.get("fallback_value"), path=f"{path}/current", **common))
        elif old_valid is False and new_valid is False:
            self.add(new_finding("variable_invalid_persists", location, message=name, after=new.get("fallback_value"), path=f"{path}/current", **common))
        elif old_valid is False and new_valid is True:
            self.add(new_finding("variable_valid_again", location, message=name, path=f"{path}/current", **common))
        old_error = self.mask(((old.get("resolution_error") or old.get("options_error")) or {}).get("message")) if (old.get("resolution_error") or old.get("options_error")) else None
        new_error = self.mask(((new.get("resolution_error") or new.get("options_error")) or {}).get("message")) if (new.get("resolution_error") or new.get("options_error")) else None
        if new_error and not old_error:
            self.add(new_finding("variable_resolution_error_new", location, message=new_error, path=f"{path}/resolution", **common))
        elif new_error and old_error:
            category = "variable_resolution_error_persists" if new_error == old_error else "variable_resolution_error_changed"
            self.add(new_finding(category, location, message=new_error, before=old_error, path=f"{path}/resolution", **common))
        elif old_error and not new_error:
            self.add(new_finding("variable_resolution_error_resolved", location, before=old_error, path=f"{path}/resolution", **common))
        pinned, resolved = new.get("pinned"), new.get("resolved")
        if pinned and resolved and canonical_json([pinned.get("value"), pinned.get("all_value")]) != canonical_json([resolved.get("value"), resolved.get("all_value")]):
            self.add(new_finding("variable_resolution_changed", location, message=name, before=pinned.get("all_value") or pinned.get("value"),
                                 after=resolved.get("all_value") or resolved.get("value"), path=f"{path}/resolution_now", **common))

    # Panel data.

    def compare_panel_data(self, pair: _PanelPair) -> None:
        """
        A panel's data on both sides, then the classification rules that apply to the whole panel.

        :param pair:
        :return:
        """

        if pair.before is None or pair.after is None:
            return
        before_error, after_error = pair.before.get("status") == "capture_error", pair.after.get("status") == "capture_error"
        if before_error or after_error:
            self.compare_capture_errors(pair, before_error, after_error)
        else:
            before_results, after_results = pair.before.get("results") or {}, pair.after.get("results") or {}
            after_has_data = {ref_id for ref_id, result in after_results.items() if result.get("status") == "ok"}
            for ref_id in sorted(set(before_results) & set(after_results)):
                self.compare_ref(pair, ref_id, before_results[ref_id], after_results[ref_id], bool(after_has_data - {ref_id}))
            self.compare_duration(pair)
        self.compare_live(pair)
        self.adjust_panel_findings(pair)
        self.findings.extend(pair.findings)
        if any(finding.classification in PROBLEM_CLASSIFICATIONS for finding in pair.findings):
            self.plugins_with_problems.add(str(pair.after_panel.get("model", {}).get("type")))
            self.plugins_with_problems |= {str((query.get("datasource") or {}).get("type")) for query in pair.after.get("queries") or []}

    def data_finding(self, pair: _PanelPair, category: str, ref_id: str | None = None, conditions: set[str] | None = None, **fields: Any) -> Finding:
        """
        A data finding of a panel, with its links, evidence and next steps.

        :param pair:
        :param category:
        :param ref_id:
        :param conditions:
        :param fields:
        :return:
        """

        datasource = {}
        for query in pair.after.get("queries") or pair.before.get("queries") or []:
            if ref_id is None or query.get("refId") == ref_id:
                datasource = {"datasource_uid": (query.get("datasource") or {}).get("uid"), "datasource_type": (query.get("datasource") or {}).get("type")}
                break
        location = self.after.location(pair.uid, pair.after, **({"ref_id": ref_id} if ref_id else {}), **datasource)
        path = f"{self.after.base(pair.uid)}/data/{safe_name(pair.key)}.json"
        pointer = f"/results/{ref_id}" if ref_id else ""
        urls = {side: url for side, url in (("before", self.before.panel_link(pair.uid, pair.before)), ("after", self.after.panel_link(pair.uid, pair.after))) if url}
        finding = new_finding(category, location, conditions or set(), grafana_urls=urls, step_fields=self.after.step_fields(pair.uid, pair.after, pair.key),
                              evidence=self.evidence(f"{self.before.base(pair.uid)}/data/{safe_name(pair.key)}.json", path, pointer),
                              path=f"dashboards/{pair.uid}/data/{pair.key}" + (f"/{ref_id}" if ref_id else ""), **fields)
        pair.findings.append(finding)
        return finding

    def compare_capture_errors(self, pair: _PanelPair, before_error: bool, after_error: bool) -> None:
        """
        A panel that could not be captured on one side or both.

        :param pair:
        :param before_error:
        :param after_error:
        :return:
        """

        old = self.mask((pair.before.get("error") or {}).get("message")) if before_error else ""
        new = self.mask((pair.after.get("error") or {}).get("message")) if after_error else ""
        if after_error and not before_error:
            self.data_finding(pair, "capture_error_new", message=new, before="captured", after=(pair.after.get("error") or {}).get("type"))
        elif after_error and before_error:
            self.data_finding(pair, "capture_error_persists" if old == new else "capture_error_changed", message=new, before=old if old != new else None)
        else:
            self.data_finding(pair, "capture_error_resolved", before=old, after="captured")

    def compare_ref(self, pair: _PanelPair, ref_id: str, old: dict[str, Any], new: dict[str, Any], others_have_data: bool) -> None:  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-branches
        """
        One refId: the status transition, else the frames.

        :param pair:
        :param ref_id:
        :param old: the before result
        :param new: the after result
        :param others_have_data: another refId of the panel returns data after
        :return:
        """

        old_status, new_status = old.get("status"), new.get("status")
        old_error, new_error = self.mask(old.get("error")), self.mask(new.get("error"))
        describe = {"ok": lambda result: f"ok: {result.get('frame_count')} frames, {result.get('row_count')} rows",
                    "no_data": lambda result: "no data", "error": lambda result: f"error: {result.get('error')}",
                    "capture_error": lambda result: f"capture error: {result.get('error')}", "skipped": lambda result: f"skipped: {result.get('reason')}"}
        before_text = describe.get(old_status, lambda result: str(old_status))(old)
        after_text = describe.get(new_status, lambda result: str(new_status))(new)
        if "skipped" in (old_status, new_status):
            return
        if old_status == new_status == "ok":
            self.compare_frames(pair, ref_id, old, new)
        elif new_status == "error" and old_status == "error":
            self.data_finding(pair, "query_error_persists" if old_error == new_error else "query_error_changed", ref_id, message=new_error,
                              before=before_text, after=after_text)
        elif new_status == "error":
            self.data_finding(pair, "query_error_new", ref_id, {"no_data_before"} if old_status == "no_data" else set(), message=new_error,
                              before=before_text, after=after_text)
        elif new_status == "capture_error":
            if old_status == "capture_error":
                self.data_finding(pair, "capture_error_persists" if old_error == new_error else "capture_error_changed", ref_id, message=new_error,
                                  before=before_text, after=after_text)
            else:
                self.data_finding(pair, "capture_error_new" if old_status in ("ok", "no_data") else "capture_error_changed", ref_id, message=new_error,
                                  before=before_text, after=after_text)
        elif old_status in ("error", "capture_error"):
            if new_status == "ok":
                self.data_finding(pair, "query_error_resolved" if old_status == "error" else "capture_error_resolved", ref_id, before=before_text, after=after_text)
            else:
                self.data_finding(pair, "query_error_changed", ref_id, message="the error became no data", before=before_text, after=after_text)
        elif old_status == "ok" and new_status == "no_data":
            datasource = self.ref_datasource(pair.after, ref_id)
            self.data_finding(pair, "no_data_new", ref_id, {"other_ref_ids_have_data"} if others_have_data else set(),
                              message=f"no data from {datasource}", before=before_text, after=after_text)
        elif old_status == "no_data" and new_status == "no_data":
            self.data_finding(pair, "no_data_persists", ref_id, message=f"no data from {self.ref_datasource(pair.after, ref_id)}")
        elif old_status == "no_data" and new_status == "ok":
            self.data_finding(pair, "data_returned_again", ref_id, before=before_text, after=after_text)

    @staticmethod
    def ref_datasource(data: dict[str, Any], ref_id: str) -> str:
        """
        "<type> <uid>" of a refId's data source.

        :param data:
        :param ref_id:
        :return:
        """

        for query in data.get("queries") or []:
            if query.get("refId") == ref_id:
                datasource = query.get("datasource") or {}
                return f"{datasource.get('type')} {datasource.get('uid')}"
        return "?"

    def compare_frames(self, pair: _PanelPair, ref_id: str, old: dict[str, Any], new: dict[str, Any]) -> None:  # pylint: disable= too-many-locals
        """
        The frames of a refId: series set, schemas, row counts, statistics (with tolerance), values hashes.

        :param pair:
        :param ref_id:
        :param old:
        :param new:
        :return:
        """

        def keyed(frames: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
            ret: dict[str, dict[str, Any]] = {}
            for frame in frames:
                key = series_key(frame)
                index = 1
                while f"{key}#{index}" in ret:
                    index += 1
                ret[f"{key}#{index}"] = frame
            return ret

        before_frames, after_frames = keyed(old.get("frames") or []), keyed(new.get("frames") or [])
        datasource = self.ref_datasource(pair.after, ref_id)
        added, removed = sorted(set(after_frames) - set(before_frames)), sorted(set(before_frames) - set(after_frames))
        if added or removed:
            self.data_finding(pair, "series_set_changed", ref_id, message=f"series of {datasource}", before=f"{len(before_frames)} series",
                              after=f"{len(after_frames)} series", details={"added": [json.loads(key.rsplit("#", 1)[0]) for key in added][:20],
                                                                           "removed": [json.loads(key.rsplit("#", 1)[0]) for key in removed][:20]})
        schema, rows, values, tiny = [], [], [], []
        for key in sorted(set(before_frames) & set(after_frames)):
            before_frame, after_frame = before_frames[key], after_frames[key]
            name = json.loads(key.rsplit("#", 1)[0])
            if before_frame.get("schema_hash") != after_frame.get("schema_hash"):
                schema.append({"series": name, "before": [[field.get("name"), field.get("type")] for field in before_frame.get("fields") or []],
                               "after": [[field.get("name"), field.get("type")] for field in after_frame.get("fields") or []]})
            elif before_frame.get("row_count") != after_frame.get("row_count"):
                rows.append({"series": name, "before": before_frame.get("row_count"), "after": after_frame.get("row_count")})
            elif before_frame.get("values_hash") != after_frame.get("values_hash"):
                deltas = self.stats_deltas(before_frame, after_frame)
                (values if deltas else tiny).append({"series": name, "deltas": deltas[:10]})
        datasource_type = datasource.split(" ", maxsplit=1)[0]
        plugin_changed = datasource_type in self.changed_plugins
        late = self.late_data(pair)
        if schema:
            self.data_finding(pair, "frame_schema_changed", ref_id, {"datasource_plugin_changed"} if plugin_changed else set(), message=f"fields of {datasource}",
                              details={"frames": schema[:20]})
        if rows:
            self.data_finding(pair, "row_count_changed", ref_id, {"late_data"} if late else set(), message=f"rows of {datasource}",
                              before=sum(item["before"] or 0 for item in rows), after=sum(item["after"] or 0 for item in rows),
                              details={"frames": rows[:20], **self.first_difference(pair, ref_id)})
        if values:
            self.data_finding(pair, "values_changed", ref_id, {"late_data"} if late else set(), message=f"values of {datasource}",
                              details={"frames": values[:20], **self.first_difference(pair, ref_id)})
        if tiny:
            self.data_finding(pair, "tiny_numeric_differences", ref_id, message="tiny numeric differences", details={"frames": tiny[:20]})

    def within_tolerance(self, before: Any, after: Any) -> bool:
        """
        Two statistics equal within the relative and absolute tolerance.

        :param before:
        :param after:
        :return:
        """

        if isinstance(before, (int, float)) and isinstance(after, (int, float)) and not isinstance(before, bool) and not isinstance(after, bool):
            return abs(before - after) <= max(self.options.tolerance_absolute, self.options.tolerance_relative * max(abs(before), abs(after)))
        return before == after

    def stats_deltas(self, before_frame: dict[str, Any], after_frame: dict[str, Any]) -> list[dict[str, Any]]:
        """
        The statistics that differ beyond the tolerance, per field.

        :param before_frame:
        :param after_frame:
        :return: [{"field", "stat", "before", "after"}]
        """

        deltas = []
        for before_field, after_field in zip(before_frame.get("fields") or [], after_frame.get("fields") or []):
            before_stats, after_stats = before_field.get("stats") or {}, after_field.get("stats") or {}
            for key in sorted(set(before_stats) | set(after_stats)):
                if key in STATS_KEYS or key in ("hash", "distinct"):
                    if not self.within_tolerance(before_stats.get(key), after_stats.get(key)):
                        deltas.append({"field": after_field.get("name"), "stat": key, "before": before_stats.get(key), "after": after_stats.get(key)})
        return deltas

    def first_difference(self, pair: _PanelPair, ref_id: str) -> dict[str, Any]:
        """
        With rows on both sides: the first timestamp (and series) whose row differs.

        :param pair:
        :param ref_id:
        :return: {"first_difference": {...}} or {}
        """

        files = (pair.before.get("rows") or {}).get("file"), (pair.after.get("rows") or {}).get("file")
        if not all(files):
            return {}
        before_rows, after_rows = self.before.read(str(files[0]), {}) or {}, self.after.read(str(files[1]), {}) or {}
        before_frames = [frame for frame in before_rows.get("frames") or [] if frame.get("ref_id") == ref_id]
        after_frames = [frame for frame in after_rows.get("frames") or [] if frame.get("ref_id") == ref_id]
        for before_frame, after_frame in zip(before_frames, after_frames):
            difference = self.first_row_difference(before_frame, after_frame)
            if difference:
                return {"first_difference": {"series": after_frame.get("name"), **difference}}
        return {}

    def first_row_difference(self, before_frame: dict[str, Any], after_frame: dict[str, Any]) -> dict[str, Any] | None:
        """
        The first time (or row index) at which two stored frames differ.

        :param before_frame:
        :param after_frame:
        :return: {"time" or "row", "before", "after"} or None
        """

        def rows_by_key(frame: dict[str, Any]) -> dict[Any, list[Any]]:
            columns = frame.get("columns") or []
            time_index = next((index for index, field in enumerate(frame.get("fields") or []) if field.get("type") == "time"), None)
            count = max((len(column) for column in columns), default=0)
            rows = [[column[index] if index < len(column) else None for column in columns] for index in range(count)]
            return {(row[time_index] if time_index is not None else position): row for position, row in enumerate(rows)}

        before_rows, after_rows = rows_by_key(before_frame), rows_by_key(after_frame)
        for key in sorted(set(before_rows) | set(after_rows), key=lambda item: (str(type(item)), item)):
            old, new = before_rows.get(key), after_rows.get(key)
            if old is None or new is None or len(old) != len(new) or not all(self.within_tolerance(a, b) for a, b in zip(old, new)):
                return {"time" if isinstance(key, (int, float)) and len(before_rows) else "row": key, "before": old, "after": new}
        return None

    def compare_duration(self, pair: _PanelPair) -> None:
        """
        A panel's request at least duration_factor times slower and at least duration_min_ms long.

        :param pair:
        :return:
        """

        before, after = (pair.before.get("timing") or {}).get("duration_ms"), (pair.after.get("timing") or {}).get("duration_ms")
        if isinstance(before, (int, float)) and isinstance(after, (int, float)) and before > 0:
            if after >= self.options.duration_factor * before and after >= self.options.duration_min_ms:
                self.data_finding(pair, "query_duration_regressed", before=before, after=after, message="slower queries")

    def compare_live(self, pair: _PanelPair) -> None:
        """
        The live check: had data before, none (or an error) after. Values are never compared.

        :param pair:
        :return:
        """

        before = self.before.read(f"{self.before.base(pair.uid)}/live/{safe_name(pair.key)}.json")
        after = self.after.read(f"{self.after.base(pair.uid)}/live/{safe_name(pair.key)}.json")
        if not before or not after or before.get("status") != "ok":
            return
        for ref_id, result in sorted((before.get("results") or {}).items()):
            new = (after.get("results") or {}).get(ref_id) if after.get("status") == "ok" else {"has_data": False, "error": (after.get("error") or {}).get("message")}
            if result.get("has_data") and new is not None and not new.get("has_data"):
                finding = self.data_finding(pair, "live_data_stopped", ref_id, message=f"live data of {self.ref_datasource(pair.after, ref_id)}",
                                            before=f"{result.get('row_count')} rows", after=f"error: {new.get('error')}" if new.get("error") else "no data",
                                            details={"before_window": before.get("window"), "after_window": after.get("window")})
                finding.evidence = [{"side": "before", "snapshot_id": self.before.id, "path": f"{self.before.base(pair.uid)}/live/{safe_name(pair.key)}.json", "pointer": f"/results/{ref_id}"},
                                    {"side": "after", "snapshot_id": self.after.id, "path": f"{self.after.base(pair.uid)}/live/{safe_name(pair.key)}.json", "pointer": f"/results/{ref_id}"}]

    def late_data(self, pair: _PanelPair) -> bool:
        """
        The before window ends too close to its capture: data that arrived late explains a difference.

        :param pair:
        :return:
        """

        window_end = (pair.before.get("window") or {}).get("to")
        return bool(self.before_captured and isinstance(window_end, (int, float))
                    and window_end > self.before_captured - self.options.late_data_minutes * 60000)

    def rollup_crossed(self, pair: _PanelPair) -> str | None:
        """
        A metrics retention rollup between the two captures for the window of the panel's data source.

        :param pair:
        :return: a message, None when no boundary was crossed
        """

        window_start = (pair.after.get("window") or {}).get("from")
        if not (self.before_captured and self.after_captured and isinstance(window_start, (int, float))):
            return None
        before_age, after_age = (self.before_captured - window_start) / 1000, (self.after_captured - window_start) / 1000
        for query in pair.after.get("queries") or []:
            datasource_type = str((query.get("datasource") or {}).get("type"))
            try:
                period = float(str(query.get("period")))
            except ValueError:
                period = None
            for low, high, age in RETENTION_ROLLUPS.get(datasource_type, ()):
                if (period is None or low <= period < high) and before_age < age <= after_age:
                    return f"{datasource_type} data older than {age // 3600} h is aggregated more coarsely: the window crossed it between the captures"
        return None

    def tool_change(self, pair: _PanelPair) -> bool:
        """
        The queries sent differ although the panel definition, the variables and the data sources did not change:
        horey built them differently (when the horey versions differ).

        :param pair:
        :return:
        """

        if canonical_json(pair.before.get("queries")) == canonical_json(pair.after.get("queries")):
            return False
        if pair.before_panel.get("definition_hash") != pair.after_panel.get("definition_hash"):
            return False
        if canonical_json((pair.before.get("variables") or {}).get("used")) != canonical_json((pair.after.get("variables") or {}).get("used")):
            return False
        uids = {str((query.get("datasource") or {}).get("uid")) for query in pair.after.get("queries") or []}
        if uids & self.changed_datasources or self.horey_versions[0] == self.horey_versions[1]:
            return False
        self.data_finding(pair, "tool_query_build_changed", message=f"query built differently by horey {self.horey_versions[0]} vs {self.horey_versions[1]}",
                          details={"before": pair.before.get("queries"), "after": pair.after.get("queries")})
        return True

    def adjust_panel_findings(self, pair: _PanelPair) -> None:
        """
        The classification rules of a panel's data findings: retention rollups, tool changes and data source setting
        changes are environment changes; data of a panel whose definition changed in a dashboard edited between the
        snapshots is an environment change one severity level lower (panels whose definition did not change keep their
        classification); data compared over other windows is unknown.

        :param pair:
        :return:
        """

        rollup = self.rollup_crossed(pair)
        tool_change = self.tool_change(pair)
        uids = {str((query.get("datasource") or {}).get("uid")) for query in pair.after.get("queries") or []}
        datasource_changed = bool(uids & self.changed_datasources)
        same_definition = pair.before_panel.get("definition_hash") == pair.after_panel.get("definition_hash")
        same_window = canonical_json([(pair.before.get("window") or {}).get(key) for key in ("from", "to")]) == \
            canonical_json([(pair.after.get("window") or {}).get(key) for key in ("from", "to")])
        adjusted = []
        for finding in pair.findings:
            if rollup and finding.category in RETENTION_CATEGORIES:
                finding = new_finding("retention_rollup", finding.location, message=rollup, before=finding.before, after=finding.after,
                                      details={**finding.details, "difference": finding.category}, evidence=finding.evidence,
                                      grafana_urls=finding.grafana_urls, path=finding.path)
            if finding.category in DATA_CATEGORIES and finding.classification in PROBLEM_CLASSIFICATIONS:
                if pair.edited and not same_definition:
                    finding.classification = "environment_change"
                    finding.severity = downgrade(finding.severity)
                    finding.details["reason"] = "the dashboard was edited between the snapshots and the panel's definition changed"
                elif tool_change or datasource_changed:
                    finding.classification = "environment_change"
                    finding.details["reason"] = "the queries were built differently by another horey version" if tool_change else "the data source settings changed"
                elif not self.baseline_matches or not same_window:
                    finding.classification = "unknown"
                    finding.details["reason"] = "the windows or variable values were not replayed"
            adjusted.append(finding)
        pair.findings = adjusted

    # Alerting.

    def compare_alerting(self) -> None:
        """
        Rules, their evaluations at the anchor, contact points, policies, time intervals, templates.

        :return:
        """

        before_rules = {uid: (self.before.read(f"alerting/rules/{safe_name(uid)}.json", {}) or {}) for uid in (self.before.manifest.get("plan") or {}).get("alert_rules") or []}
        after_rules = {uid: (self.after.read(f"alerting/rules/{safe_name(uid)}.json", {}) or {}) for uid in (self.after.manifest.get("plan") or {}).get("alert_rules") or []}
        if (self.before.manifest.get("plan") or {}).get("alert_rules") is not None and (self.after.manifest.get("plan") or {}).get("alert_rules") is not None:
            for uid in sorted(set(before_rules) | set(after_rules)):
                old, new = before_rules.get(uid), after_rules.get(uid)
                location = {"alert_rule_uid": uid, "alert_rule_title": ((new or old or {}).get("normalized") or {}).get("title")}
                path = f"alerting/rules/{uid}"
                if new is None:
                    self.add(new_finding("alert_rule_missing", location, path=path))
                    continue
                if old is None:
                    self.add(new_finding("alert_rule_added", location, path=path))
                    continue
                changes = json_diff(old.get("normalized") or {}, new.get("normalized") or {})
                if changes:
                    edited = old.get("updated") and new.get("updated") and old.get("updated") != new.get("updated") and old.get("api_variant") == new.get("api_variant")
                    self.add(new_finding("alert_rule_changed", location, {"edited"} if edited else set(), message=changes_message(changes),
                                         details={"changes": changes}, evidence=self.evidence(f"alerting/rules/{safe_name(uid)}.json", f"alerting/rules/{safe_name(uid)}.json", "/normalized"),
                                         path=path))
                self.compare_evaluation(uid, location)
        self.compare_contact_points()
        self.compare_documents("alerting/policies.json", "trees", "notification_policy_changed", "policies")
        self.compare_named("alerting/time_intervals.json", "time_intervals", "time_interval_changed")
        self.compare_named("alerting/templates.json", "templates", "template_changed")

    def compare_evaluation(self, uid: str, location: dict[str, Any]) -> None:  # pylint: disable= too-many-locals
        """
        A rule's evaluation at the anchor on both sides.

        :param uid:
        :param location:
        :return:
        """

        path = f"alerting/evaluations/{safe_name(uid)}.json"
        old, new = self.before.read(path), self.after.read(path)
        if not old or not new:
            return
        common = {"evidence": self.evidence(path, path, ""), "step_fields": {"anchor": self.after.manifest.get("anchor")}, "path": f"alerting/evaluations/{uid}"}
        old_error = self.mask((old.get("error") or {}).get("message")) if old.get("status") != "ok" else None
        new_error = self.mask((new.get("error") or {}).get("message")) if new.get("status") != "ok" else None
        if new_error and not old_error:
            self.add(new_finding("alert_rule_evaluation_changed", location, {"now_error"}, message=new_error, before="ok", after=new_error, **common))
        elif new_error and old_error:
            category = "alert_rule_evaluation_error_persists" if new_error == old_error else "alert_rule_evaluation_changed"
            self.add(new_finding(category, location, message=new_error, before=old_error, after=new_error, **common))
        elif old_error:
            self.add(new_finding("alert_rule_evaluation_recovered", location, before=old_error, after="ok", **common))
        else:
            old_states = {canonical_json(item.get("labels")): item.get("state") for item in old.get("condition_instances") or []}
            new_states = {canonical_json(item.get("labels")): item.get("state") for item in new.get("condition_instances") or []}
            deltas = []
            for ref_id in sorted(set(old.get("results") or {}) & set(new.get("results") or {})):
                for before_frame, after_frame in zip((old["results"][ref_id].get("frames") or []), (new["results"][ref_id].get("frames") or [])):
                    deltas += [{"ref_id": ref_id, **delta} for delta in self.stats_deltas(before_frame, after_frame)]
            if old_states != new_states or deltas:
                self.add(new_finding("alert_rule_evaluation_changed", location, message="condition states changed" if old_states != new_states else "values changed",
                                     before=old.get("summary"), after=new.get("summary"), details={"value_deltas": deltas[:20]}, **common))

    def compare_contact_points(self) -> None:
        """
        Contact points matched by uid, then by title.

        :return:
        """

        old_document, new_document = self.before.read("alerting/contact_points.json", {}) or {}, self.after.read("alerting/contact_points.json", {}) or {}
        if "contact_points" not in old_document or "contact_points" not in new_document:
            return

        def comparable(item: dict[str, Any]) -> dict[str, Any]:
            return {"title": item.get("title"), "provenance": item.get("provenance"),
                    "integrations": [{**{key: value for key, value in integration.items() if key != "version"}, "version": integration.get("version") or "v1"}
                                     for integration in item.get("integrations") or []]}

        new_items = list(new_document["contact_points"])
        for old in old_document["contact_points"]:
            match = next((item for item in new_items if old.get("uid") and item.get("uid") == old.get("uid")), None) or \
                next((item for item in new_items if item.get("title") == old.get("title")), None)
            location = {"contact_point": old.get("title")}
            if match is None:
                self.add(new_finding("contact_point_missing", location, path=f"alerting/contact_points/{old.get('title')}"))
                continue
            new_items.remove(match)
            changes = json_diff(comparable(old), comparable(match))
            if changes:
                self.add(new_finding("contact_point_changed", location, message=changes_message(changes), details={"changes": changes},
                                     path=f"alerting/contact_points/{old.get('title')}"))
        for new in new_items:
            self.add(new_finding("contact_point_added", {"contact_point": new.get("title")}, path=f"alerting/contact_points/{new.get('title')}"))

    def compare_documents(self, path: str, key: str, category: str, item: str) -> None:
        """
        A whole document (the notification policy trees) compared.

        :param path:
        :param key:
        :param category:
        :param item:
        :return:
        """

        old, new = self.before.read(path, {}) or {}, self.after.read(path, {}) or {}
        if key not in old or key not in new:
            return
        changes = json_diff(old[key], new[key])
        if changes:
            self.add(new_finding(category, {"item": item}, message=changes_message(changes), details={"changes": changes}, path=f"alerting/{item}"))

    def compare_named(self, path: str, key: str, category: str) -> None:
        """
        Items with a name (time intervals, templates) compared by name.

        :param path:
        :param key:
        :param category:
        :return:
        """

        old_document, new_document = self.before.read(path, {}) or {}, self.after.read(path, {}) or {}
        if key not in old_document or key not in new_document:
            return
        old_items = {str(item.get("name")): item for item in old_document[key]}
        new_items = {str(item.get("name")): item for item in new_document[key]}
        for name in sorted(set(old_items) | set(new_items)):
            if name not in new_items:
                message = "removed"
            elif name not in old_items:
                message = "added"
            else:
                changes = json_diff(old_items[name], new_items[name])
                message = changes_message(changes) if changes else ""
            if message:
                self.add(new_finding(category, {"item": name}, message=message, path=f"{path[:-5]}/{name}"))
