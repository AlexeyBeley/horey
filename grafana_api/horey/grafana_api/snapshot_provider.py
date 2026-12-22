"""
The Grafana snapshot provider (horey.snapshot_contract): what a Grafana snapshot captures and how. The engine
(horey.infrastructure_api.snapshot_engine) runs the phases, with the budget, retries, concurrency, slots, storage and
retention; the phases record dashboards, panels, variables, the data panels return, data sources, plugins and alerting.
Grafana is never changed: only GET requests, and POST to /api/ds/query and the alert rule evaluation.

A snapshot replays exactly: the anchor, the per panel windows, intervalMs / maxDataPoints and the variable values of a
baseline are reused, so differences come from Grafana, not from the measurement.

Imports only the snapshot contract and horey.grafana_api (rule R3 of the contract), never the engine.
"""
# pylint: disable= too-many-lines

import copy
import dataclasses
from typing import Any, Callable, ClassVar, Iterator
from urllib.parse import quote

import requests
from horey.h_logger import get_logger

from horey.grafana_api import __version__
from horey.grafana_api.data_source import DataSource
from horey.grafana_api.grafana_api import GrafanaAPI, GrafanaAPIError, GrafanaDeadlineError, GrafanaQueryError
from horey.grafana_api.mcp_formatting import summarize_dashboard, summarize_receiver
from horey.grafana_api.receiver import Receiver
from horey.grafana_api.snapshot_capture import (DATASOURCE_FIELDS, GRAFANA_NON_DETERMINISTIC_QUERY_TYPES, cap_rows, costly_query_kind,
                                                dashboard_meta, datasource_uid_of, effective_panel, enabled_feature_toggles, iterate_panels,
                                                library_element_document, library_panel_uid, normalize_alert_rule, normalize_panel,
                                                normalize_time_intervals, sanitize_datasource, server_documents, special_datasource,
                                                summarize_plugin, summarize_results, template_documents, variable_definition)
from horey.grafana_api.snapshot_findings import CATEGORIES, GRAFANA_FINDING_SETTINGS
from horey.grafana_api.snapshot_compare import CompareOptions, GrafanaComparison
from horey.grafana_api.snapshot_health import GrafanaView, collect_health_findings
from horey.grafana_api.snapshot_report import GRAFANA_REPORT_PROFILE
from horey.grafana_api.snapshot_windows import calculate_interval, dashboard_window, panel_window, query_parameters
from horey.grafana_api.template_variables import ResolvedVariable, TemplateVariables
from horey.grafana_api.time_utils import CalendarSettings
from horey.snapshot_contract import CONTRACT_VERSION
from horey.snapshot_contract.hashing import json_sha256
from horey.snapshot_contract.model import (Area, BudgetStop, Identity, Phase, PreflightCheck, PreflightResult, SnapshotError, SnapshotOptionsBase,
                                           StorageSettings)
from horey.snapshot_contract.paths import safe_name
from horey.snapshot_contract.sanitize import mask_identity, mask_volatile, sanitize, sanitize_message
from horey.snapshot_contract.timeutil import utc_now_iso
from horey.snapshot_contract.versions import parse_version

logger = get_logger()

FORMAT_VERSION = "1.0.0"
# Grafana versions: older ones are refused unless allow_unsupported_version. The tests run against every version of
# TESTED_GRAFANA_VERSIONS: adding a release to the tests is a one-line change.
MIN_GRAFANA_VERSION = (12, 2, 1)
TESTED_GRAFANA_VERSIONS = ("12.2.1", "13.4.0")
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
SERVER_FILES = ("server/health.json", "server/build_info.json", "server/settings.json", "server/feature_toggles.json", "server/plugins.json")
ALERTING_FILES = ("alerting/states.json", "alerting/contact_points.json", "alerting/policies.json", "alerting/time_intervals.json",
                  "alerting/templates.json")
# Variable types without a list of options.
NO_OPTIONS_VARIABLE_TYPES = ("adhoc", "groupby")
REQUIRED_PERMISSIONS = (("dashboards:read", "read the dashboards", "always"), ("datasources:query", "query the data sources", "include_data"),
                        ("alert.rules:read", "read the alert rules", "include_alerting"))
PREFLIGHT_CHECK_ID = "grafana.access"
# Where the Grafana snapshots live: <system temp>/horey_mcp/grafana_api/snapshots, or this environment variable.
ROOT_ENVIRONMENT_VARIABLE = "HOREY_GRAFANA_SNAPSHOTS_DIR"
# At most this many snapshots per Grafana server (server key), incomplete ones included.
RETENTION_LIMIT = 3
GRAFANA_STORAGE_SETTINGS = StorageSettings(product="grafana_api", environment_variable=ROOT_ENVIRONMENT_VARIABLE, version_block="grafana",
                                           version_field="version", retention_limit=RETENTION_LIMIT, server_label="Grafana server")
MAX_ERROR_LIST = 50


class GrafanaPreflightProblem(Exception):
    """
    A failed Grafana preflight step: the message says what to fix.
    """


@dataclasses.dataclass
class SnapshotOptions(SnapshotOptionsBase):  # pylint: disable= too-many-instance-attributes
    """
    Everything a Grafana snapshot depends on (the generic options are SnapshotOptionsBase's); recorded in the manifest,
    a resumed snapshot reads them from there.
    Scope filters combine with AND: a dashboard is captured when it is one of dashboard_uids (if given), in one of
    folder_uids or their subfolders (if given) and has at least one of tags (if given).
    """

    dashboard_uids: list[str] | None = None
    folder_uids: list[str] | None = None
    tags: list[str] | None = None
    include_data: bool = True
    include_alerting: bool = True
    include_live_check: bool = True
    store_rows: bool = True
    store_log_rows: bool = False
    max_rows_per_frame: int = 10000
    max_bytes_per_panel: int = 5 * 1024 * 1024
    max_data_points: int = 1000
    max_variable_options: int = 500
    max_panels: int = 2000
    max_window_days: float = 7
    # One window for every dashboard, e.g. ("now-1h", "now"): resolved against the anchor. None - each dashboard's own.
    window_from: str | None = None
    window_to: str | None = None
    live_window_minutes: float = 15
    live_lag_minutes: float = 2
    concurrency_per_datasource: int = 2
    allow_unsupported_version: bool = False

    POSITIVE_INTEGERS: ClassVar[tuple[str, ...]] = ("max_rows_per_frame", "max_bytes_per_panel", "max_data_points", "max_variable_options", "max_panels",
                                                    "concurrency", "concurrency_per_datasource", "retry_attempts")
    POSITIVE_NUMBERS: ClassVar[tuple[str, ...]] = ("max_window_days", "anchor_lag_minutes", "anchor_granularity_minutes", "live_window_minutes",
                                                   "request_timeout_seconds", "retry_max_seconds")

    @classmethod
    def low_impact(cls, **overrides: Any) -> "SnapshotOptions":
        """
        One request at a time with a pause between requests, for sensitive production data sources.

        :param overrides: other options
        :return:
        """

        return cls(**{"concurrency": 1, "concurrency_per_datasource": 1, "request_delay_seconds": 0.5, **overrides})

    def validate_more(self) -> None:
        """
        The Grafana checks: the live window, the fixed window, the scope filters.

        :return:
        """

        if self.live_lag_minutes < 0 or self.live_lag_minutes >= self.live_window_minutes:
            raise ValueError("live_lag_minutes must be at least 0 and less than live_window_minutes")
        if (self.window_from is None) != (self.window_to is None):
            raise ValueError("Pass both window_from and window_to, or neither")
        for name in ("dashboard_uids", "folder_uids", "tags"):
            if not self.is_strings(getattr(self, name)):
                raise ValueError(f"{name} must be a list of non-empty strings or None")


def error_info(error: BaseException) -> dict[str, Any]:
    """
    A structured error for an item file: type, the full message without secrets, a masked copy for comparisons and
    the HTTP status code.

    :param error:
    :return: {"type", "message", "message_masked", "status_code" (HTTP errors)}
    """

    status_code = None
    if isinstance(error, GrafanaAPIError):
        status_code = error.status_code
        message = f"HTTP {error.status_code} from {error.method} {error.request_path}: {GrafanaAPI.full_error_message(error)}"
        error_type = "http_error"
    elif isinstance(error, requests.Timeout):
        error_type, message = "timeout", f"Grafana did not answer in time: {error}"
    elif isinstance(error, requests.ConnectionError):
        error_type, message = "connection_error", f"Could not connect to Grafana: {error}"
    elif isinstance(error, GrafanaQueryError):
        error_type, message = "evaluation_error", error.full_message
    elif isinstance(error, ValueError) and str(error).startswith("Data source not found"):
        error_type, message = "datasource_missing", str(error)
    elif isinstance(error, ValueError) and str(error).startswith("Variable "):
        error_type, message = "variable_resolution", str(error)
    elif isinstance(error, ValueError):
        error_type, message = "query_build_error", str(error)
    else:
        error_type, message = type(error).__name__, str(error)
    message = sanitize_message(message)
    ret: dict[str, Any] = {"type": error_type, "message": message, "message_masked": mask_volatile(message)}
    if status_code is not None:
        ret["status_code"] = status_code
    return ret


class GrafanaErrorClassifier:
    """
    How the engine treats GrafanaAPI's errors: a deadline error is a budget stop; timeouts, connection errors, 429 and
    5xx are retried; every error is described by error_info.
    """

    @staticmethod
    def is_budget_stop(error: BaseException) -> bool:
        """
        GrafanaAPI stopped before the call's deadline.

        :param error:
        :return:
        """

        return isinstance(error, GrafanaDeadlineError)

    @staticmethod
    def unwrap(error: BaseException) -> BaseException:
        """
        GrafanaAPI's internal retries (disabled in the run's copy) raise TimeoutError from the GrafanaAPIError.

        :param error:
        :return:
        """

        return error.__cause__ if isinstance(error, TimeoutError) and isinstance(error.__cause__, GrafanaAPIError) else error

    @staticmethod
    def is_retryable(error: BaseException) -> bool:
        """
        Timeouts, connection errors, 429 and 5xx.

        :param error: unwrapped
        :return:
        """

        return isinstance(error, (requests.Timeout, requests.ConnectionError)) or (isinstance(error, GrafanaAPIError) and error.status_code in RETRY_STATUS_CODES)

    @staticmethod
    def describe(error: BaseException) -> dict[str, Any]:
        """
        error_info.

        :param error: unwrapped
        :return:
        """

        return error_info(error)


@dataclasses.dataclass
class _PanelJob:  # pylint: disable= too-many-instance-attributes
    """
    What capturing one panel needs: built in the main thread, the request sent by a worker.
    """

    key: str
    panel: dict[str, Any]
    window: dict[str, Any]
    params: dict[str, Any]
    queries: list[dict[str, Any]]
    results: dict[str, Any]
    used: dict[str, Any]
    warnings: list[str]
    pinned: bool
    window_source: str


@dataclasses.dataclass
class _DashboardContext:  # pylint: disable= too-many-instance-attributes
    """
    One dashboard during the data phase.
    """

    uid: str
    model: dict[str, Any]
    meta: dict[str, Any]
    window: dict[str, Any]
    calendar: CalendarSettings
    panels: list[tuple[str, dict[str, Any]]]
    template: TemplateVariables
    query_template: TemplateVariables
    in_baseline: bool


class GrafanaCapture:  # pylint: disable= too-many-public-methods
    """
    One create call's Grafana phases over the engine's capture context (horey.snapshot_contract's CaptureContext): each
    phase skips what is done, until the snapshot is complete or the budget is used.
    """

    def __init__(self, provider: "GrafanaSnapshotProvider", ctx: Any) -> None:
        self.provider = provider
        self.ctx = ctx
        self.api: GrafanaAPI = ctx.client
        self.options: SnapshotOptions = ctx.options
        self.stopped = False
        self.api.api_variants.update({key: value for key, value in (ctx.manifest.get("api_variants") or {}).items() if key in ("folders", "dashboards")})

    def phases(self) -> list[Phase]:
        """
        The phases, in order.

        :return:
        """

        return [Phase(name, lambda ctx, method=method: method()) for name, method in (
            ("server", self.phase_server), ("datasources", self.phase_datasources), ("folders", self.phase_folders),
            ("dashboard_list", self.phase_dashboard_list), ("dashboard_models", self.phase_dashboard_models),
            ("dashboard_data", self.phase_dashboard_data), ("alerting", self.phase_alerting))]

    def datasource_slots(self, uids: list[str]) -> Any:
        """
        Hold a concurrency slot of each data source (concurrency_per_datasource), shared by every run of the process.

        :param uids:
        :return:
        """

        return self.ctx.slots([f"{self.provider.identity().server_key}#datasource:{uid}" for uid in uids], self.options.concurrency_per_datasource)

    def sync_progress(self) -> None:
        """
        Before a manifest save: the API variants learned and the progress per item type.

        :return:
        """

        self.ctx.manifest["api_variants"] = {**(self.ctx.manifest.get("api_variants") or {}), **self.api.api_variants}
        self.refresh_progress()

    def refresh_progress(self) -> None:
        """
        The progress per item type from the files and the plan: done / total / errors.

        :return:
        """

        plan = self.ctx.manifest.get("plan") or {}
        dashboards = [entry for entry in plan.get("dashboards") or [] if entry.get("state") != "missing"]
        progress = self.ctx.manifest.setdefault("progress", {})

        def update(kind: str, done: int, total: int) -> None:
            entry = progress.setdefault(kind, {"done": 0, "total": 0, "errors": 0})
            entry.update({"done": done, "total": max(total, done)})

        update("server", sum(self.ctx.has(path) for path in SERVER_FILES), len(SERVER_FILES))
        update("folders", int(self.ctx.has("folders.json")), 1)
        update("library_panels", len(self.ctx.list_files("library_panels")), 0)
        update("variables", sum(len(self.ctx.list_files(f"dashboards/{safe_name(entry['uid'])}/variables")) for entry in dashboards),
               sum(int(entry.get("variables") or 0) for entry in dashboards))
        datasource_uids = list(self.ctx.read("datasources/list.json", {}).get("datasources") or []) if self.ctx.has("datasources/list.json") else []
        update("datasources", int(self.ctx.has("datasources/list.json")) + sum(self.ctx.has(f"datasources/{safe_name(item.get('uid'))}/health.json")
                                                                         for item in datasource_uids), 1 + len(datasource_uids))
        update("dashboards", sum(entry.get("state") in ("complete", "error") for entry in dashboards), len(dashboards))
        with_queries = sum(int(entry.get("panels_with_queries") or 0) for entry in dashboards)
        data_done = sum(len([name for name in self.ctx.list_files(f"dashboards/{safe_name(entry['uid'])}/data")
                             if name.endswith(".json") and not name.endswith(".rows.json.gz")]) for entry in dashboards)
        update("panels", data_done, with_queries if self.options.include_data else 0)
        if self.options.include_data and self.options.include_live_check:
            update("live", sum(len(self.ctx.list_files(f"dashboards/{safe_name(entry['uid'])}/live")) for entry in dashboards),
                   with_queries)
        if self.options.include_alerting:
            rules = plan.get("alert_rules") or []
            update("alert_rules", len(self.ctx.list_files("alerting/rules")), len(rules))
            update("alert_evaluations", len(self.ctx.list_files("alerting/evaluations")), len(rules))
            update("alerting", sum(self.ctx.has(path) for path in ALERTING_FILES), len(ALERTING_FILES))

    # Server, data sources, folders.

    def phase_server(self) -> bool:
        """
        server/health.json, build_info.json, settings.json, feature_toggles.json, plugins.json.

        :return:
        """

        done = self.ctx.file_item("server/health.json", "server", lambda: server_documents(self.api.get_server_health(), {})["health"])
        if done and not all(self.ctx.has(path) for path in SERVER_FILES[1:4]):
            if not self.ctx.can_start() and not self.ctx.abandoned:
                return False
            if self.ctx.abandoned:
                for path in SERVER_FILES[1:4]:
                    self.ctx.file_item(path, "server", dict)
            else:
                settings, info = self.ctx.attempt("server/frontend_settings", lambda: self.api.get("frontend/settings", old_style=True))
                featuremgmt = self._optional_get("featuremgmt")
                if "error" in info:
                    documents = {"build_info": {"capture_error": info["error"]}, "settings": {"capture_error": info["error"]},
                                 "feature_toggles": {"capture_error": info["error"]}}
                else:
                    documents = {**server_documents({}, settings), "feature_toggles": enabled_feature_toggles(settings, featuremgmt)}
                for name in ("build_info", "settings", "feature_toggles"):
                    self.ctx.write(f"server/{name}.json", documents[name])
                    self.ctx.item_done("server", error="error" in info)
        done = done and self.ctx.file_item("server/plugins.json", "server", lambda: {"plugins": sorted(
            (summarize_plugin(plugin) for plugin in self.api.get("plugins", old_style=True, params={"embedded": 0}) or [] if isinstance(plugin, dict)),
            key=lambda plugin: str(plugin["id"]))})
        if done:
            health, build_info = self.ctx.read("server/health.json", {}), self.ctx.read("server/build_info.json", {})
            self.ctx.manifest["grafana"] = {"version": health.get("version") or build_info.get("version"), "commit": health.get("commit") or build_info.get("commit"),
                                        "edition": build_info.get("edition"), "database": health.get("database")}
        return done

    def _optional_get(self, path: str) -> Any:
        """
        A GET whose failure (403, 404) only means the endpoint is not available.

        :param path:
        :return: None on failure
        """

        try:
            return self.api.get(path, old_style=True)
        except GrafanaDeadlineError as error_inst:
            raise BudgetStop() from error_inst
        except (GrafanaAPIError, requests.RequestException, ValueError):
            return None

    def phase_datasources(self) -> bool:
        """
        datasources/list.json (settings without secrets) and datasources/<uid>/health.json.

        :return:
        """

        if not self.ctx.file_item("datasources/list.json", "datasources", self._datasources_document):
            return False
        document = self.ctx.read("datasources/list.json", {})
        self._load_datasources(document)
        jobs = (self.ctx.guarded(f"datasources/{safe_name(uid)}/health.json", "datasources", self._health_job(uid))
                for uid in [item.get("uid") for item in document.get("datasources") or []] if not self.ctx.has(f"datasources/{safe_name(uid)}/health.json"))
        return self.ctx.run_jobs(jobs)

    def _datasources_document(self) -> dict[str, Any]:
        """
        Every data source, sanitized: from GET /api/datasources and each one's GET /api/datasources/uid/<uid>; when
        the list is forbidden, from the frontend settings.

        :return:
        """

        try:
            listed = self.api.get("datasources", old_style=True) or []
            variant = "api"
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 403:
                raise
            settings = self.api.get("frontend/settings", old_style=True) or {}
            listed = [{key: value for key, value in item.items() if key in DATASOURCE_FIELDS + ("jsonData",)}
                      for item in (settings.get("datasources") or {}).values() if isinstance(item, dict) and item.get("uid")]
            variant = "frontend_settings"
        datasources = []
        for item in listed:
            if not isinstance(item, dict) or not item.get("uid"):
                continue
            detail = item
            if variant == "api":
                try:
                    detail = {**item, **(self.api.get_datasource(item["uid"]) or {})}
                except GrafanaAPIError:
                    detail = item
            datasources.append(sanitize_datasource(detail))
        self.api.api_variants["datasources"] = variant
        return {"source": variant, "datasources": sorted(datasources, key=lambda datasource: str(datasource["uid"]))}

    def _load_datasources(self, document: dict[str, Any]) -> None:
        """
        Give the HTTP client the data sources (for resolving panel data source references) without listing them again.

        :param document: datasources/list.json
        :return:
        """

        self.api.datasources = [DataSource({key: value for key, value in item.items() if key in ("uid", "name", "type", "isDefault", "jsonData", "url", "access", "database", "readOnly")})
                                for item in document.get("datasources") or [] if isinstance(item, dict)]

    def _health_job(self, uid: str) -> Callable[[], None]:
        """
        The health check of one data source.

        :param uid:
        :return:
        """

        def job() -> None:
            path = f"datasources/{safe_name(uid)}/health.json"
            if self.ctx.abandoned:
                self.ctx.write(path, {"uid": uid, "capture_error": self.ctx.abandon_error()})
                self.ctx.item_done("datasources", error=True)
                return
            with self.datasource_slots([uid]):
                health, info = self.ctx.attempt(path, lambda: self.api.check_datasource_health(uid))
            if "error" in info:
                document = {"uid": uid, "capture_error": info["error"]}
            else:
                message = sanitize_message(str(health.get("message") or ""))
                document = {"uid": uid, "status": health.get("status"), "message": message, "message_masked": mask_volatile(message)}
                details = health.get("details")
                if isinstance(details, dict):
                    document["details"] = {str(key): sanitize_message(str(value)) for key, value in details.items() if isinstance(value, (str, int, float, bool))}
            self.ctx.write(path, document)
            self.ctx.item_done("datasources", error="error" in info or document.get("status") not in ("OK", "NOT_SUPPORTED"))

        return job

    def phase_folders(self) -> bool:
        """
        folders.json: uid, title, parent uid and path.

        :return:
        """

        def produce() -> dict[str, Any]:
            folders = self.api.init_folders()
            by_uid = {folder.metadata.get("name"): folder for folder in folders if isinstance(folder.metadata, dict)}

            def path(uid: str | None, depth: int = 0) -> list[str]:
                folder = by_uid.get(uid)
                if folder is None or depth > 20:
                    return []
                return path(folder.parent_uid, depth + 1) + [str(folder.title)]

            return {"api_variant": self.api.api_variants.get("folders"),
                    "folders": sorted(({"uid": uid, "title": folder.title, "parent_uid": folder.parent_uid, "path": path(uid)}
                                       for uid, folder in by_uid.items()), key=lambda item: str(item["uid"]))}

        return self.ctx.file_item("folders.json", "folders", produce)

    # Dashboards: the list and the scope.

    def phase_dashboard_list(self) -> bool:
        """
        The dashboards in scope (dashboards/list.json and the plan); a replay takes the baseline's list: dashboards
        new since the baseline are marked new, the ones that no longer exist missing.

        :return:
        """

        plan = self.ctx.manifest.setdefault("plan", {})
        if plan.get("dashboards") is not None:
            return True
        if not self.ctx.can_start() and not self.ctx.abandoned:
            return False
        if self.ctx.abandoned:
            refs, info = [], {"error": self.ctx.abandon_error()}
        else:
            refs, info = self.ctx.attempt("dashboards/list", self.api.list_dashboard_refs)
        if "error" in info:
            plan["dashboards_error"] = info["error"]
            refs = []
        scope = self.ctx.manifest.get("scope") or {}
        in_scope = self._filter_scope(refs or [], scope)
        entries = {ref["uid"]: {**ref, "state": "pending", "new": False} for ref in in_scope}
        if self.ctx.baseline is not None:
            baseline_entries = {entry["uid"]: entry for entry in (self.ctx.baseline.get("plan") or {}).get("dashboards") or [] if entry.get("state") != "missing"}
            for uid, entry in entries.items():
                entry["new"] = uid not in baseline_entries
            for uid, entry in baseline_entries.items():
                if uid not in entries:
                    entries[uid] = {"uid": uid, "title": entry.get("title"), "folder_uid": entry.get("folder_uid"), "tags": entry.get("tags") or [],
                                    "state": "missing", "new": False}
        elif scope.get("dashboard_uids"):
            for uid in scope["dashboard_uids"]:
                entries.setdefault(uid, {"uid": uid, "title": None, "folder_uid": None, "tags": [], "state": "missing", "new": False})
        plan["dashboards"] = sorted(entries.values(), key=lambda entry: str(entry["uid"]))
        self.ctx.manifest["api_variants"] = {**(self.ctx.manifest.get("api_variants") or {}), **self.api.api_variants}
        self.write_dashboard_list()
        self.ctx.save()
        return True

    def _filter_scope(self, refs: list[dict[str, Any]], scope: dict[str, Any]) -> list[dict[str, Any]]:
        """
        The dashboards matching every given filter: dashboard uids, folder uids (subfolders included), tags (any).

        :param refs:
        :param scope:
        :return:
        """

        uids, tags = set(scope.get("dashboard_uids") or []), set(scope.get("tags") or [])
        folders = None
        if scope.get("folder_uids"):
            folders = set(scope["folder_uids"])
            parents = {item["uid"]: item.get("parent_uid") for item in self.ctx.read("folders.json", {}).get("folders") or []}
            for uid in parents:
                ancestor, depth = parents.get(uid), 0
                while ancestor and depth < 50:
                    if ancestor in scope["folder_uids"]:
                        folders.add(uid)
                        break
                    ancestor, depth = parents.get(ancestor), depth + 1
        return [ref for ref in refs if (not uids or ref["uid"] in uids) and (folders is None or ref.get("folder_uid") in folders)
                and (not tags or tags & set(ref.get("tags") or []))]

    # Dashboards: the models.

    def phase_dashboard_models(self) -> bool:
        """
        Per dashboard: model.json, meta.json, summary.json, panels/<id>.json and its library panels; then the panel
        limit is checked before any data is captured.

        :return:
        """

        for entry in self.ctx.manifest["plan"]["dashboards"]:
            if entry["state"] != "pending":
                continue
            if self.ctx.abandoned:
                entry["state"] = "error"
                self.ctx.write(f"dashboards/{safe_name(entry['uid'])}/meta.json", {"capture_error": self.ctx.abandon_error()})
                continue
            if not self.ctx.can_start():
                return False
            response, info = self.ctx.attempt(f"dashboard:{entry['uid']}", lambda uid=entry["uid"]: self.api.get_dashboard(uid))
            if "error" in info:
                if info["error"].get("status_code") == 404:
                    entry["state"] = "missing"
                else:
                    entry["state"] = "error"
                    self.ctx.write(f"dashboards/{safe_name(entry['uid'])}/meta.json", {"capture_error": info["error"]})
                self.ctx.item_done("dashboards", error=True)
            else:
                try:
                    self.store_dashboard(entry, response)
                except BudgetStop:
                    raise
                except Exception as error_inst:  # pylint: disable= broad-exception-caught
                    logger.exception(f"Snapshot {self.ctx.snapshot_id}: dashboard {entry['uid']} could not be stored")
                    entry["state"] = "error"
                    self.ctx.write(f"dashboards/{safe_name(entry['uid'])}/meta.json", {"capture_error": self.ctx.internal_error(error_inst)})
            self.ctx.save()
        total = sum(int(entry.get("panels") or 0) for entry in self.ctx.manifest["plan"]["dashboards"])
        if total > self.options.max_panels:
            raise SnapshotError(f"The scope has {total} panels, more than max_panels={self.options.max_panels}: narrow it with dashboard_uids, "
                                f"folder_uids or tags, or raise max_panels")
        self.write_dashboard_list()
        return True

    def store_dashboard(self, entry: dict[str, Any], response: dict[str, Any], version_history: list[Any] | None = None) -> None:  # pylint: disable= too-many-locals
        """
        Write a dashboard's model, meta, summary, panels and library panels.

        :param entry: its plan entry, updated
        :param response: get_dashboard
        :param version_history: earlier versions seen during this snapshot
        :return:
        """

        uid, model, meta = entry["uid"], response.get("dashboard") or {}, response.get("meta") or {}
        base = f"dashboards/{safe_name(uid)}"
        self.ctx.write(f"{base}/model.json", model)
        library = self.library_elements(model)
        panels = []
        for key, panel in iterate_panels(model):
            library_uid = library_panel_uid(panel)
            effective = effective_panel(panel, library.get(library_uid) if library_uid else None)
            normalized = normalize_panel(effective, uid, library_uid)
            self.ctx.write(f"{base}/panels/{safe_name(key)}.json", normalized)
            panels.append(normalized)
        baseline_meta = self.ctx.read_baseline(f"{base}/meta.json") if not entry.get("new") else None
        window = (baseline_meta or {}).get("capture", {}).get("window") or dashboard_window(
            model, self.ctx.manifest["anchor_ms"], (self.options.window_from, self.options.window_to) if self.options.window_from else None,
            int(self.options.max_window_days * 86400000))
        url = f"{self.ctx.manifest.get('server_url')}{meta.get('url') or f'/d/{uid}'}"
        try:
            summary = summarize_dashboard(model, meta, url)
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            summary = {"error": error_info(error_inst)}
        self.ctx.write(f"{base}/summary.json", summary)
        targets = sum(len([target for target in (panel["model"].get("targets") or []) if isinstance(target, dict) and not target.get("hide")])
                      for panel in panels if panel["has_queries"])
        entry.update({"title": model.get("title") or entry.get("title"), "state": "fetched", "panels": len(panels),
                      "window": {"from": window["from"], "to": window["to"]},
                      "panels_with_queries": sum(panel["has_queries"] for panel in panels), "targets": targets,
                      "variables": len(((model.get("templating") or {}).get("list")) or [])})
        versions = list(version_history or []) + [meta.get("version")]
        self.ctx.write(f"{base}/meta.json", {"uid": uid, "title": model.get("title"), "meta": dashboard_meta(meta), "url": url,
                                         "schema_version": model.get("schemaVersion"), "version": meta.get("version", model.get("version")),
                                         "capture": {"api_variant": "legacy:/api/dashboards/uid", "window": window,
                                                     "versions_seen": versions, "changed_during_snapshot": len(set(map(str, versions))) > 1}})

    def library_elements(self, model: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """
        The library elements a dashboard references, fetched once per snapshot (library_panels/<uid>.json).

        :param model:
        :return: {uid: document}
        """

        ret = {}
        for _, panel in iterate_panels(model):
            uid = library_panel_uid(panel)
            if uid is None or uid in ret:
                continue
            path = f"library_panels/{safe_name(uid)}.json"
            if not self.ctx.has(path):
                result, info = self.ctx.attempt(path, lambda uid=uid: self.api.get(f"library-elements/{quote(uid, safe='')}", old_style=True))
                document = {"uid": uid, "capture_error": info["error"]} if "error" in info else library_element_document((result or {}).get("result") or {})
                self.ctx.write(path, document)
                self.ctx.item_done("library_panels", error="error" in info)
            ret[uid] = self.ctx.read(path, {})
        return ret

    # Dashboards: variables and panel data.

    def phase_dashboard_data(self) -> bool:
        """
        Per dashboard: the variables, the panel data and the live check.

        :return:
        """

        if not self.options.include_data:
            for entry in self.ctx.manifest["plan"]["dashboards"]:
                if entry["state"] == "fetched":
                    entry["state"] = "complete"
            return True
        for entry in self.ctx.manifest["plan"]["dashboards"]:
            if entry["state"] != "fetched":
                continue
            if not self.capture_dashboard(entry):
                return False
            if entry["state"] == "fetched":
                entry["state"] = "complete"
            self.ctx.item_done("dashboards", error=entry["state"] != "complete")
            self.write_dashboard_list()
            self.ctx.save()
        return True

    def capture_dashboard(self, entry: dict[str, Any]) -> bool:
        """
        One dashboard's variables and panels. The model is fetched again: its queries are sent exactly as they are
        stored in Grafana, and a version change since the model was stored marks the dashboard changed_during_snapshot.

        :param entry:
        :return: False when the budget stopped it
        """

        context = self.dashboard_context(entry)
        if context is None:
            return not self.stopped
        if not self.capture_variables(context):
            return False
        jobs = self.panel_jobs(context, live=False)
        if not self.ctx.run_jobs(jobs):
            return False
        if self.options.include_live_check:
            return self.ctx.run_jobs(self.panel_jobs(context, live=True))
        return True

    def dashboard_context(self, entry: dict[str, Any]) -> _DashboardContext | None:  # pylint: disable= too-many-locals
        """
        Fetch the dashboard again and prepare its variables.

        :param entry:
        :return: None when it can not be captured (recorded) or the budget stopped (self.stopped)
        """

        uid = entry["uid"]
        base = f"dashboards/{safe_name(uid)}"
        meta_document = self.ctx.read(f"{base}/meta.json", {})
        if self.ctx.abandoned:
            response, info = None, {"error": self.ctx.abandon_error()}
        else:
            if not self.ctx.can_start():
                self.stopped = True
                return None
            try:
                response, info = self.ctx.attempt(f"dashboard_data:{uid}", lambda: self.api.get_dashboard(uid))
            except BudgetStop:
                self.stopped = True
                return None
        if "error" in info:
            self.write_panels_error(entry, info["error"])
            return None
        meta = response.get("meta") or {}
        if str(meta.get("version")) != str(meta_document.get("version")):
            logger.info(f"Snapshot {self.ctx.snapshot_id}: dashboard {uid} changed during the snapshot ({meta_document.get('version')} -> {meta.get('version')})")
            self.store_dashboard(entry, response, version_history=(meta_document.get("capture") or {}).get("versions_seen"))
            entry["changed_during_snapshot"] = True
            meta_document = self.ctx.read(f"{base}/meta.json", {})
        model = response.get("dashboard") or {}
        library = {uid_: self.ctx.read(f"library_panels/{safe_name(uid_)}.json", {}) for uid_ in
                   {library_panel_uid(panel) for _, panel in iterate_panels(model)} - {None}}
        panels = [(key, effective_panel(panel, library.get(library_panel_uid(panel)) if library_panel_uid(panel) else None))
                  for key, panel in iterate_panels(model)]
        window = (meta_document.get("capture") or {}).get("window") or dashboard_window(model, self.ctx.manifest["anchor_ms"])
        resolver_model = {**model, "time": {"from": window["from"], "to": window["to"]}}
        template = TemplateVariables(model, resolver=self.api.variable_options_resolver(resolver_model), max_all_values=self.options.max_variable_options)
        query_template = template
        in_baseline = self.ctx.baseline is not None and not entry.get("new")
        if in_baseline:
            query_template = TemplateVariables(model, resolver=self.api.variable_options_resolver(resolver_model), max_all_values=self.options.max_variable_options)
        return _DashboardContext(uid, model, meta_document, window, CalendarSettings.from_dashboard(model), panels, template, query_template, in_baseline)

    def write_panels_error(self, entry: dict[str, Any], error: dict[str, Any]) -> None:
        """
        A dashboard that can not be fetched again: every panel with queries gets a capture_error data file.

        :param entry:
        :param error:
        :return:
        """

        base = f"dashboards/{safe_name(entry['uid'])}"
        for name in self.ctx.list_files(f"{base}/panels"):
            panel = self.ctx.read(f"{base}/panels/{name}", {})
            if panel.get("has_queries") and not self.ctx.has(f"{base}/data/{name}"):
                self.ctx.write(f"{base}/data/{name}", {"dashboard_uid": entry["uid"], "panel_id": panel.get("panel_id"), "status": "capture_error",
                                                   "error": error, "results": {}})
                self.ctx.item_done("panels", error=True)
        entry["state"] = "error"

    def capture_variables(self, context: _DashboardContext) -> bool:
        """
        variables/<name>.json per variable, in the dashboard's order (dependencies first); stored ones are loaded
        into the templates instead of being resolved again.

        :param context:
        :return: False when the budget stopped it
        """

        base = f"dashboards/{safe_name(context.uid)}/variables"
        for name, model in context.template.models.items():
            path = f"{base}/{safe_name(name)}.json"
            document = self.ctx.read(path)
            if document is None:
                if not self.ctx.can_start() and not self.ctx.abandoned:
                    return False
                try:
                    document = self.variable_document(context, name, model)
                except (GrafanaDeadlineError, BudgetStop):
                    return False
                self.ctx.write(path, document)
                self.ctx.item_done("variables", error=bool(document.get("options_error") or document.get("resolution_error")))
                document = self.ctx.read(path)
            if document.get("resolved"):
                context.template.cache.setdefault(name, ResolvedVariable(**document["resolved"]))
            if context.query_template is not context.template:
                state = document.get("pinned") or document.get("resolved")
                if state:
                    context.query_template.cache[name] = ResolvedVariable(**state)
        return True

    def variable_document(self, context: _DashboardContext, name: str, model: dict[str, Any]) -> dict[str, Any]:
        """
        One variable: its definition, its options (capped, with the count and a hash), whether the saved value is
        valid and the fallback, how it resolves by default, the baseline's value it is pinned to (replays) and the
        value the panels use.

        :param context:
        :param name:
        :param model:
        :return:
        """

        template = context.template
        warnings_before = len(template.warnings)
        document: dict[str, Any] = {"name": name, "definition": variable_definition(model)}
        options = None
        if model.get("type") in NO_OPTIONS_VARIABLE_TYPES:
            document["options"] = None
        elif self.ctx.abandoned:
            document["options_error"] = self.ctx.abandon_error()
        else:
            options, info = self.ctx.attempt(f"variable:{context.uid}:{name}", lambda: template.options(name))
            if "error" in info:
                document["options_error"] = info["error"]
            elif options is not None:
                document["options"] = {"count": len(options), "hash": json_sha256(options)[:32], "values": options[:self.options.max_variable_options],
                                       "truncated": len(options) > self.options.max_variable_options}
        if options:
            document["current_is_valid"], document["fallback_value"] = GrafanaAPI.check_current_value(model, options)
        elif options is not None:
            document["current_is_valid"], document["fallback_value"] = None, None
        if not self.ctx.abandoned:
            try:
                resolved = template.resolve(name)
                document["resolved"] = dataclasses.asdict(resolved)
            except GrafanaDeadlineError:
                raise
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                document["resolution_error"] = error_info(error_inst)
        pinned = None
        if context.in_baseline:
            baseline_variable = self.ctx.read_baseline(f"dashboards/{safe_name(context.uid)}/variables/{safe_name(name)}.json") or {}
            pinned = baseline_variable.get("used")
            if pinned and "[email:" in str(pinned):
                template.warnings.append(f"{name}: the baseline value holds a masked email address, it can not be replayed: resolved by default")
                pinned = None
        document["pinned"] = pinned
        document["used"] = pinned or document.get("resolved")
        document["warnings"] = [sanitize_message(warning) for warning in template.warnings[warnings_before:]]
        return document

    def panel_jobs(self, context: _DashboardContext, live: bool) -> Iterator[Callable[[], None]]:
        """
        The jobs of the panels with queries whose data (or live) file is missing. Queries are built here, in the main
        thread: the templates are not shared across threads.

        :param context:
        :param live:
        :return:
        """

        base = f"dashboards/{safe_name(context.uid)}"
        for key, panel in context.panels:
            if panel.get("type") == "row" or not any(isinstance(target, dict) and not target.get("hide") for target in panel.get("targets") or []):
                continue
            data_path = f"{base}/data/{safe_name(key)}.json"
            path = f"{base}/live/{safe_name(key)}.json" if live else data_path
            if self.ctx.has(path) or (live and not self.ctx.has(data_path)):
                continue
            try:
                job = self.build_panel_job(context, key, panel)
            except GrafanaDeadlineError as error_inst:
                raise BudgetStop() from error_inst
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                logger.exception(f"Snapshot {self.ctx.snapshot_id}: the queries of {path} could not be built")
                error = self.ctx.internal_error(error_inst)
                yield lambda path=path, error=error, panel=panel: (self.ctx.write(path, {"dashboard_uid": context.uid, "panel_id": panel.get("id"),
                                                                                     "status": "capture_error", "error": error, "results": {}}),
                                                                    self.ctx.item_done("live" if live else "panels", error=True))
                continue
            kind = "live" if live else "panels"
            yield self.ctx.guarded(path, kind, (lambda job=job: self.live_job(context, job)) if live else (lambda job=job: self.data_job(context, job)))

    def build_panel_job(self, context: _DashboardContext, key: str, panel: dict[str, Any]) -> _PanelJob:  # pylint: disable= too-many-locals
        """
        A panel's window, query parameters and queries: from the baseline in a replay, else computed. Targets that
        can not be built (an unresolvable variable, a missing data source) are recorded per refId.

        :param context:
        :param key:
        :param panel:
        :return:
        """

        template = context.query_template
        baseline_data = self.ctx.read_baseline(f"dashboards/{safe_name(context.uid)}/data/{safe_name(key)}.json") if context.in_baseline else None

        def interpolate(text: str) -> str:
            return template.interpolate_string(text, "glob")

        template.used, warnings_before = {}, len(template.warnings)
        if baseline_data and baseline_data.get("window") and baseline_data.get("query_parameters"):
            window, params, window_source = dict(baseline_data["window"]), dict(baseline_data["query_parameters"]), "baseline"
        else:
            window = panel_window(panel, context.window, self.ctx.manifest["anchor_ms"], context.calendar, interpolate, int(self.options.max_window_days * 86400000))
            datasource = self._datasource_of(panel.get("datasource"))
            params = query_parameters(panel, window, self.options.max_data_points, (datasource or {}).get("jsonData", {}).get("timeInterval"), interpolate)
            window_source = "computed"
        queries, results = [], {}
        for index, target in enumerate(panel.get("targets") or []):
            if not isinstance(target, dict) or target.get("hide"):
                continue
            ref_id = str(target.get("refId") or chr(ord("A") + index % 26))
            built = self._build_target(panel, {**target, "refId": ref_id}, template, params)
            if isinstance(built, dict) and "refId" in built:
                queries.append(built)
            else:
                results[ref_id] = built
        return _PanelJob(key, panel, window, params, queries, results, dict(template.used), [sanitize_message(warning) for warning in template.warnings[warnings_before:]],
                         template is not context.template, window_source)

    def _datasource_of(self, reference: Any) -> dict[str, Any] | None:
        """
        The data source a reference points at, None when it does not resolve.

        :param reference:
        :return:
        """

        uid = datasource_uid_of(reference)
        for datasource in self.api.datasources:
            if uid in (datasource.dict_src.get("uid"), datasource.dict_src.get("name")):
                return datasource.dict_src
        return None

    def _default_datasource(self) -> str | None:
        """
        The uid of the default data source.

        :return:
        """

        return next((datasource.dict_src.get("uid") for datasource in self.api.datasources if datasource.dict_src.get("isDefault")), None)

    def _build_target(self, panel: dict[str, Any], target: dict[str, Any], template: TemplateVariables, params: dict[str, Any]) -> dict[str, Any]:
        """
        One target as a query, or the refId's result when it is not queried: "skipped" (-- Dashboard --, random
        -- Grafana -- data) or "capture_error" (it can not be built).

        :param panel:
        :param target:
        :param template:
        :param params:
        :return: the query (has "refId"), else {"status", ...}
        """

        reference = target.get("datasource") or panel.get("datasource")
        kind = special_datasource(reference)
        if kind == "dashboard" or special_datasource(panel.get("datasource")) == "dashboard":
            return {"status": "skipped", "reason": "the -- Dashboard -- data source reuses another panel's results", "source_panel_id": target.get("panelId")}
        if kind == "mixed" or reference is None:
            reference = self._default_datasource()
        if kind == "grafana" and str(target.get("queryType") or "") in GRAFANA_NON_DETERMINISTIC_QUERY_TYPES:
            return {"status": "skipped", "reason": f"-- Grafana -- {target.get('queryType') or 'randomWalk'} data is random or live: not compared"}
        try:
            datasource = {"uid": "grafana", "type": "datasource"} if kind == "grafana" else self.api.resolve_datasource(reference, template)
            query = template.interpolate_target(target, datasource.get("type"))
        except GrafanaDeadlineError:
            raise
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            error = error_info(error_inst)
            return {"status": "capture_error", "error": error["message"], "error_masked": error["message_masked"], "error_type": error["type"]}
        query["datasource"] = {"uid": datasource["uid"], "type": datasource.get("type")}
        query["maxDataPoints"] = params["max_data_points"]
        query["intervalMs"] = params["interval_ms"]
        return query

    def data_job(self, context: _DashboardContext, job: _PanelJob) -> None:
        """
        Send a panel's queries (one /api/ds/query request, partial results kept) and write its data and rows files.

        :param context:
        :param job:
        :return:
        """

        base = f"dashboards/{safe_name(context.uid)}"
        started = self.ctx.clock.monotonic()
        response, info = None, {"attempts": 0}
        if self.ctx.abandoned:
            info = {"attempts": 0, "error": self.ctx.abandon_error()}
        elif job.queries:
            uids = [query["datasource"]["uid"] for query in job.queries if special_datasource(query["datasource"]) != "expression"]
            with self.datasource_slots(uids):
                response, info = self.ctx.attempt(f"data:{context.uid}:{job.key}", lambda: self.api.query_datasources(
                    job.queries, time_from=job.window["from"], time_to=job.window["to"], allow_partial=True))
        document = self.panel_document(context, job)
        rows: list[dict[str, Any]] = []
        if "error" in info:
            document.update({"status": "capture_error", "error": info["error"]})
        elif response is not None:
            results, rows = summarize_results(sanitize(response), [query["refId"] for query in job.queries],
                                              {"store_rows": self.options.store_rows, "store_log_rows": self.options.store_log_rows,
                                               "logs_panel": job.panel.get("type") == "logs", "max_rows_per_frame": self.options.max_rows_per_frame})
            document["results"].update(results)
        elif not job.results:
            document.update({"status": "capture_error", "error": {"type": "no_queries", "message": "No target could be queried", "message_masked": "No target could be queried"}})
        else:
            failed = [result for result in job.results.values() if result.get("status") == "capture_error"]
            if failed:
                document.update({"status": "capture_error", "error": {"type": failed[0].get("error_type"), "message": failed[0].get("error"),
                                                                      "message_masked": failed[0].get("error_masked")}})
        rows_document = cap_rows(rows, self.options.max_bytes_per_panel)
        if rows_document is not None:
            self.ctx.write_gzip(f"{base}/data/{safe_name(job.key)}.rows.json.gz", rows_document)
            document["rows"] = {"file": f"{base}/data/{safe_name(job.key)}.rows.json.gz", "frames": len(rows),
                                "truncated": any(frame["truncated"] for frame in rows), "cut_to_max_bytes": rows_document["cut_to_max_bytes"]}
        else:
            document["rows"] = {"file": None, "reason": "store_rows is off" if not self.options.store_rows else "no rows to store, or only log rows (store_log_rows is off)"}
        document["timing"] = {"duration_ms": round((self.ctx.clock.monotonic() - started) * 1000), "attempts": info.get("attempts", 0)}
        self.ctx.write(f"{base}/data/{safe_name(job.key)}.json", document)
        self.ctx.item_done("panels", error=document["status"] != "ok" or any(result.get("status") in ("error", "capture_error") for result in document["results"].values()))

    def panel_document(self, context: _DashboardContext, job: _PanelJob) -> dict[str, Any]:
        """
        The deterministic part of a panel's data file.

        :param context:
        :param job:
        :return:
        """

        return {"dashboard_uid": context.uid, "panel_id": job.panel.get("id"), "panel_key": job.key, "panel_title": job.panel.get("title"),
                "panel_type": job.panel.get("type"), "status": "ok", "window": job.window, "window_source": job.window_source,
                "query_parameters": job.params, "variables": {"used": job.used, "pinned": job.pinned}, "queries": job.queries,
                "datasources": sorted({f"{query['datasource'].get('type')}:{query['datasource'].get('uid')}" for query in job.queries}),
                "results": dict(job.results), "warnings": job.warnings}

    def live_job(self, context: _DashboardContext, job: _PanelJob) -> None:
        """
        The live check: the same queries over [now - live_window, now - live_lag], recording only whether data came
        back, the row counts and errors.

        :param context:
        :param job:
        :return:
        """

        path = f"dashboards/{safe_name(context.uid)}/live/{safe_name(job.key)}.json"
        now_ms = round(self.ctx.clock.now().timestamp() * 1000)
        window = {"from": now_ms - int(self.options.live_window_minutes * 60000), "to": now_ms - int(self.options.live_lag_minutes * 60000)}
        interval_ms, interval = calculate_interval(window["from"], window["to"], job.params["max_data_points"], job.params.get("min_interval"))
        queries = [{**query, "intervalMs": interval_ms} for query in job.queries]
        started = self.ctx.clock.monotonic()
        response, info = None, {"attempts": 0}
        if self.ctx.abandoned:
            info = {"attempts": 0, "error": self.ctx.abandon_error()}
        elif queries:
            uids = [query["datasource"]["uid"] for query in queries if special_datasource(query["datasource"]) != "expression"]
            with self.datasource_slots(uids):
                response, info = self.ctx.attempt(f"live:{context.uid}:{job.key}", lambda: self.api.query_datasources(
                    queries, time_from=window["from"], time_to=window["to"], allow_partial=True))
        document: dict[str, Any] = {"dashboard_uid": context.uid, "panel_id": job.panel.get("id"), "window": window,
                                    "query_parameters": {"interval_ms": interval_ms, "interval": interval}, "status": "ok", "results": {}}
        if "error" in info:
            document.update({"status": "capture_error", "error": info["error"]})
        elif response is not None:
            results, _ = summarize_results(sanitize(response), [query["refId"] for query in queries], {"store_rows": False})
            document["results"] = {ref_id: {"status": result["status"], "has_data": result["row_count"] > 0, "row_count": result["row_count"],
                                            "frame_count": result["frame_count"], **({"error": result["error"], "error_masked": result["error_masked"]}
                                                                                    if result.get("error") else {})}
                                   for ref_id, result in results.items()}
        document["timing"] = {"duration_ms": round((self.ctx.clock.monotonic() - started) * 1000), "attempts": info.get("attempts", 0)}
        self.ctx.write(path, document)
        self.ctx.item_done("live", error=document["status"] != "ok")

    # Alerting.

    def phase_alerting(self) -> bool:
        """
        alerting/rules/<uid>.json, evaluations/<uid>.json (at the anchor), states, contact points, policies, time
        intervals, templates.

        :return:
        """

        if not self.options.include_alerting:
            return True
        plan = self.ctx.manifest["plan"]
        if plan.get("alert_rules") is None:
            if not self.ctx.can_start() and not self.ctx.abandoned:
                return False
            if self.ctx.abandoned:
                rules, info = [], {"error": self.ctx.abandon_error()}
            else:
                rules, info = self.ctx.attempt("alerting/rules", self.list_alert_rules)
            if "error" in info:
                plan["alert_rules_error"] = info["error"]
                rules = []
            for rule in rules:
                self.ctx.write(f"alerting/rules/{safe_name(rule['uid'])}.json", rule)
                self.ctx.item_done("alert_rules")
            plan["alert_rules"] = sorted(rule["uid"] for rule in rules)
            self.ctx.save()
        jobs = (self.ctx.guarded(f"alerting/evaluations/{safe_name(uid)}.json", "alert_evaluations", self.evaluation_job(uid))
                for uid in plan["alert_rules"] if not self.ctx.has(f"alerting/evaluations/{safe_name(uid)}.json"))
        if not self.ctx.run_jobs(jobs):
            return False
        producers: list[tuple[str, Callable[[], Any]]] = [
            ("alerting/states.json", self.rule_states), ("alerting/contact_points.json", self.contact_points),
            ("alerting/policies.json", self.policies), ("alerting/time_intervals.json", self.time_intervals),
            ("alerting/templates.json", self.templates)]
        for path, produce in producers:
            if not self.ctx.file_item(path, "alerting", produce):
                return False
        return True

    def list_alert_rules(self) -> list[dict[str, Any]]:
        """
        Every alert rule, raw and normalized: rules.alerting.grafana.app/v1beta1, else the provisioning API (with the
        group intervals).

        :return:
        """

        try:
            items = self.api.get_paginated_items(self.api._alert_rules_path())
            variant = "rules.alerting.grafana.app/v1beta1"
            rules = [{"uid": (item.get("metadata") or {}).get("name"), "api_variant": variant, "raw": item, **normalize_alert_rule(item, variant)}
                     for item in items if isinstance(item, dict)]
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            variant = "provisioning"
            items = [item for item in self.api.get("v1/provisioning/alert-rules", old_style=True) or [] if isinstance(item, dict)]
            intervals: dict[tuple[Any, Any], int | None] = {}
            for folder_uid, group in sorted({(item.get("folderUID"), item.get("ruleGroup")) for item in items}, key=str):
                group_document = self.api.get(f"v1/provisioning/folder/{quote(str(folder_uid), safe='')}/rule-groups/{quote(str(group), safe='')}", old_style=True)
                intervals[(folder_uid, group)] = (group_document or {}).get("interval")
            rules = [{"uid": item.get("uid"), "api_variant": variant, "raw": item,
                      **normalize_alert_rule(item, variant, intervals.get((item.get("folderUID"), item.get("ruleGroup"))))} for item in items]
        self.api.api_variants["alert_rules"] = variant
        return [rule for rule in rules if rule["uid"]]

    def evaluation_job(self, uid: str) -> Callable[[], None]:
        """
        Evaluate a rule at the snapshot's anchor (a replay: the baseline's anchor).

        :param uid:
        :return:
        """

        def job() -> None:
            path = f"alerting/evaluations/{safe_name(uid)}.json"
            rule = self.ctx.read(f"alerting/rules/{safe_name(uid)}.json", {})
            uids = [query.get("datasource_uid") for query in (rule.get("normalized") or {}).get("queries") or []
                    if query.get("datasource_uid") and special_datasource(query.get("datasource_uid")) != "expression"]
            started = self.ctx.clock.monotonic()
            if self.ctx.abandoned:
                evaluation, info = None, {"attempts": 0, "error": self.ctx.abandon_error()}
            else:
                with self.datasource_slots(uids):
                    evaluation, info = self.ctx.attempt(path, lambda: self.api.evaluate_alert_rule(uid, now=self.ctx.manifest["anchor_ms"]))
            document: dict[str, Any] = {"uid": uid, "evaluated_at": self.ctx.manifest["anchor"]}
            if "error" in info:
                document.update({"status": "error" if info["error"]["type"] == "evaluation_error" else "capture_error", "error": info["error"]})
            else:
                document.update(self.evaluation_document(evaluation))
            document["timing"] = {"duration_ms": round((self.ctx.clock.monotonic() - started) * 1000), "attempts": info.get("attempts", 0)}
            self.ctx.write(path, document)
            self.ctx.item_done("alert_evaluations", error=document["status"] != "ok")

        return job

    @staticmethod
    def evaluation_document(evaluation: dict[str, Any]) -> dict[str, Any]:
        """
        An evaluation's results: per refId the status, error and frame fingerprints; the condition per series.

        :param evaluation: GrafanaAPI.evaluate_alert_rule
        :return:
        """

        from horey.grafana_api.mcp_formatting import condition_instances  # pylint: disable= import-outside-toplevel
        definition, response = evaluation["definition"], sanitize(evaluation["response"])
        ref_ids = [str(query.get("refId")) for query in definition.get("data") or []]
        results, _ = summarize_results(response, ref_ids, {"store_rows": False})
        condition = definition.get("condition") or (ref_ids[-1] if ref_ids else None)
        instances = condition_instances((response.get("results") or {}).get(condition) or {})
        condition_error = (results.get(condition) or {}).get("error")
        return {"endpoint": evaluation.get("endpoint"), "condition": condition, "status": "error" if condition_error else "ok",
                **({"error": {"type": "condition_error", "message": condition_error, "message_masked": mask_volatile(condition_error)}} if condition_error else {}),
                "results": results, "condition_instances": sorted(instances, key=lambda item: json_sha256(item["labels"])),
                "summary": {state: len([item for item in instances if item["state"] == state]) for state in ("firing", "normal", "no value")}}

    def rule_states(self) -> dict[str, Any]:
        """
        The current rule states, for information.

        :return:
        """

        states = {}
        for group in self.api.get_alert_rule_states():
            for rule in group.get("rules") or []:
                uid = (rule.get("labels") or {}).get("__alert_rule_uid__") or rule.get("uid")
                if uid:
                    states[str(uid)] = {"name": rule.get("name"), "folder": group.get("file"), "group": group.get("name"), "state": rule.get("state"),
                                        "health": rule.get("health"), "last_error": sanitize_message(str(rule.get("lastError") or "")) or None,
                                        "alerts": len(rule.get("alerts") or [])}
        return {"states": dict(sorted(states.items()))}

    def contact_points(self) -> dict[str, Any]:
        """
        The contact points, allowlisted settings only (summarize_receiver).

        :return:
        """

        try:
            receivers, variant = self.api.init_receivers(), "receivers"
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            receivers, variant = self.api.get_contact_points(), "provisioning"
        self.api.api_variants["contact_points"] = variant
        return {"api_variant": variant, "contact_points": sorted((summarize_receiver(receiver) for receiver in receivers),
                                                                 key=lambda item: (str(item.get("title")), str(item.get("uid"))))}

    def policies(self) -> dict[str, Any]:
        """
        The notification policy trees, normalized.

        :return:
        """

        source, trees = self.api.get_routing_trees()
        self.api.api_variants["policies"] = source
        return {"api_variant": source, "default": next(iter(trees), None), "trees": trees}

    def time_intervals(self) -> dict[str, Any]:
        """
        The mute and active time intervals.

        :return:
        """

        try:
            items = [item.get("spec") or {} for item in self.api.get_paginated_items(f"{Receiver.API_VERSION}/namespaces/{self.api.namespace}/timeintervals")]
            variant = "timeintervals"
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            items, variant = self.api.get("v1/provisioning/mute-timings", old_style=True) or [], "provisioning"
        self.api.api_variants["time_intervals"] = variant
        return {"api_variant": variant, "time_intervals": normalize_time_intervals(items)}

    def templates(self) -> dict[str, Any]:
        """
        The notification templates: names and content hashes.

        :return:
        """

        try:
            items = [{"name": (item.get("spec") or {}).get("title"), "content": (item.get("spec") or {}).get("content")}
                     for item in self.api.get_paginated_items(f"{Receiver.API_VERSION}/namespaces/{self.api.namespace}/templategroups")]
            variant = "templategroups"
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            items = [{"name": item.get("name"), "content": item.get("template")} for item in self.api.get("v1/provisioning/templates", old_style=True) or []
                     if isinstance(item, dict)]
            variant = "provisioning"
        self.api.api_variants["templates"] = variant
        return {"api_variant": variant, "templates": template_documents(items)}

    def write_dashboard_list(self) -> None:
        """
        dashboards/list.json from the plan.

        :return:
        """

        plan = self.ctx.manifest.get("plan") or {}
        self.ctx.write("dashboards/list.json", {"api_variant": self.api.api_variants.get("dashboards") or (self.ctx.manifest.get("api_variants") or {}).get("dashboards"),
                                            "scope": self.ctx.manifest.get("scope"), "error": plan.get("dashboards_error"),
                                            "dashboards": [{key: entry.get(key) for key in ("uid", "title", "folder_uid", "tags", "state", "new",
                                                                                            "changed_during_snapshot", "panels", "panels_with_queries", "window")}
                                                           for entry in plan.get("dashboards") or []]})

    def summarize_items(self) -> None:  # pylint: disable= too-many-locals, too-many-branches
        """
        counts, errors, error_list and query_counts from the item files.

        :return:
        """

        plan = self.ctx.manifest.get("plan") or {}
        dashboards = [entry for entry in plan.get("dashboards") or [] if entry.get("state") != "missing"]
        errors: dict[str, int] = {}
        error_list: list[dict[str, Any]] = []
        query_counts: dict[str, dict[str, Any]] = {}

        def add(error_type: str, item: str, error: Any) -> None:
            errors[error_type] = errors.get(error_type, 0) + 1
            message = error.get("message") if isinstance(error, dict) else error
            error_list.append({"item": item, "type": error_type, "message": mask_volatile(str(message or ""))[:300]})

        for entry in plan.get("dashboards") or []:
            if entry.get("state") == "error":
                add("dashboard_error", f"dashboards/{entry['uid']}", self.ctx.read(f"dashboards/{safe_name(entry['uid'])}/meta.json", {}).get("capture_error"))
            elif entry.get("state") == "missing":
                add("dashboard_missing", f"dashboards/{entry['uid']}", "the dashboard does not exist")
        variables = 0
        for entry in dashboards:
            base = f"dashboards/{safe_name(entry['uid'])}"
            for name in self.ctx.list_files(f"{base}/variables"):
                variables += 1
                document = self.ctx.read(f"{base}/variables/{name}", {})
                for key in ("options_error", "resolution_error"):
                    if document.get(key):
                        add("variable_error", f"{base}/variables/{name}", document[key])
                        break
            for name in self.ctx.list_files(f"{base}/data"):
                if name.endswith(".gz"):
                    continue
                self._summarize_data_file(f"{base}/data/{name}", add, query_counts)
        for name in self.ctx.list_files("library_panels"):
            if self.ctx.read(f"library_panels/{name}", {}).get("capture_error"):
                add("library_panel_error", f"library_panels/{name}", self.ctx.read(f"library_panels/{name}", {})["capture_error"])
        for item in (self.ctx.read("datasources/list.json", {}) or {}).get("datasources") or []:
            health = self.ctx.read(f"datasources/{safe_name(item['uid'])}/health.json", {})
            if health.get("capture_error"):
                add("datasource_health_error", f"datasources/{item['uid']}", health["capture_error"])
            elif health.get("status") not in (None, "OK", "NOT_SUPPORTED"):
                add("datasource_unhealthy", f"datasources/{item['uid']}", health.get("message"))
        for path in [*SERVER_FILES, "datasources/list.json", "folders.json", *ALERTING_FILES]:
            document = self.ctx.read(path, {})
            if isinstance(document, dict) and document.get("capture_error"):
                add("capture_error", path, document["capture_error"])
        for uid in plan.get("alert_rules") or []:
            evaluation = self.ctx.read(f"alerting/evaluations/{safe_name(uid)}.json", {})
            if evaluation.get("status") in ("error", "capture_error"):
                add("evaluation_error", f"alerting/evaluations/{uid}", evaluation.get("error"))
        for key in ("dashboards_error", "alert_rules_error"):
            if plan.get(key):
                add("capture_error", key, plan[key])
        if self.options.include_live_check:
            for counts in query_counts.values():
                counts["live_queries"] = counts["queries"]
        self.ctx.manifest["errors"] = dict(sorted(errors.items()))
        self.ctx.manifest["error_list"] = sorted(error_list, key=lambda item: item["item"])[:MAX_ERROR_LIST]
        self.ctx.manifest["query_counts"] = dict(sorted(query_counts.items()))
        self.ctx.manifest["counts"] = {"dashboards": len(dashboards), "dashboards_missing": len(plan.get("dashboards") or []) - len(dashboards),
                                   "panels": sum(int(entry.get("panels") or 0) for entry in dashboards),
                                   "panels_with_queries": sum(int(entry.get("panels_with_queries") or 0) for entry in dashboards),
                                   "targets": sum(int(entry.get("targets") or 0) for entry in dashboards), "variables": variables,
                                   "datasources": len((self.ctx.read("datasources/list.json", {}) or {}).get("datasources") or []),
                                   "folders": len((self.ctx.read("folders.json", {}) or {}).get("folders") or []),
                                   "library_panels": len(self.ctx.list_files("library_panels")),
                                   "plugins": len((self.ctx.read("server/plugins.json", {}) or {}).get("plugins") or []),
                                   "alert_rules": len(plan.get("alert_rules") or [])}

    def _summarize_data_file(self, path: str, add: Callable[[str, str, Any], None], query_counts: dict[str, dict[str, Any]]) -> None:
        """
        The errors and query counts of one data file.

        :param path:
        :param add:
        :param query_counts:
        :return:
        """

        document = self.ctx.read(path, {})
        if document.get("status") == "capture_error":
            add("capture_error", path, document.get("error"))
        for ref_id, result in sorted((document.get("results") or {}).items()):
            if result.get("status") == "error":
                add("query_error", f"{path}#{ref_id}", result.get("error"))
            elif result.get("status") == "capture_error":
                add("capture_error", f"{path}#{ref_id}", result.get("error"))
        for query in document.get("queries") or []:
            datasource_type = str((query.get("datasource") or {}).get("type"))
            counts = query_counts.setdefault(datasource_type, {"queries": 0, "costly": {}})
            counts["queries"] += 1
            kind = costly_query_kind(query)
            if kind:
                counts["costly"][kind] = counts["costly"].get(kind, 0) + 1



class GrafanaSnapshotDescriptor:
    """
    The Grafana product, statically (horey.snapshot_contract's SnapshotProviderDescriptor): everything offline - compare,
    health, list, get, delete - needs no Grafana client.
    """

    name = "grafana_api"
    contract_version = CONTRACT_VERSION
    format_version = FORMAT_VERSION
    tool_label = "horey.grafana_api"
    tool_version_key = "horey_grafana_api_version"
    storage_settings = GRAFANA_STORAGE_SETTINGS
    finding_settings = GRAFANA_FINDING_SETTINGS
    categories = CATEGORIES
    report_profile = GRAFANA_REPORT_PROFILE
    # Grafana keeps its pre-refactor create order: the baseline check first, the incomplete snapshot check under the lock.
    local_preflight = False

    @staticmethod
    def make_compare_options(**raw: Any) -> CompareOptions:
        """
        CompareOptions from arguments (unknown keys ignored).

        :param raw:
        :return:
        """

        names = {field.name for field in dataclasses.fields(CompareOptions)}
        return CompareOptions(**{key: value for key, value in raw.items() if key in names})

    @staticmethod
    def compare_areas(ctx: Any) -> list[Area]:
        """
        The Grafana areas of one comparison.

        :param ctx:
        :return:
        """

        return GrafanaComparison(ctx).areas()

    @staticmethod
    def compare_summary(view: Any) -> dict[str, Any]:
        """
        The Grafana version and edition of a side of a comparison.

        :param view:
        :return:
        """

        grafana = view.manifest.get("grafana") or {}
        return {"grafana_version": grafana.get("version"), "edition": grafana.get("edition")}

    @staticmethod
    def health_checks(ctx: Any) -> None:
        """
        The Grafana health check of one snapshot.

        :param ctx:
        :return:
        """

        for finding in collect_health_findings(GrafanaView(ctx.view), ctx.target_version):
            ctx.add(finding)

    @staticmethod
    def version_of(manifest: dict[str, Any]) -> tuple[int, int, int] | None:
        """
        The Grafana version a snapshot was taken of.

        :param manifest:
        :return:
        """

        return parse_version((manifest.get("grafana") or {}).get("version"))


GRAFANA_DESCRIPTOR = GrafanaSnapshotDescriptor()


class GrafanaSnapshotProvider(GrafanaSnapshotDescriptor):  # pylint: disable= too-many-public-methods
    """
    The Grafana snapshot provider of one GrafanaAPI (one configuration, one namespace): the live hooks.
    """

    def __init__(self, grafana_api: GrafanaAPI, configuration_name: str | None = None) -> None:
        """
        :param grafana_api: the HTTP client; it is copied per run, never changed.
        :param configuration_name: the configuration file name, for the preflight messages
        """

        self.grafana_api = grafana_api
        self.configuration_name = configuration_name

    def identity(self) -> Identity:
        """
        The Grafana server: its address and namespace.

        :return:
        """

        return Identity.from_address(self.grafana_api.public_address, self.grafana_api.namespace)

    @staticmethod
    def make_options(**raw: Any) -> SnapshotOptions:
        """
        SnapshotOptions from arguments or a manifest (unknown keys ignored).

        :param raw:
        :return:
        """

        return SnapshotOptions.from_dict(raw)  # type: ignore[return-value]

    @staticmethod
    def error_classifier() -> GrafanaErrorClassifier:
        """
        GrafanaAPI's errors.

        :return:
        """

        return GrafanaErrorClassifier()

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> GrafanaAPI:
        """
        A copy of the HTTP client with its own timeout, deadline, clock and caches.

        :param timeout:
        :param deadline:
        :param clock:
        :param budget:
        :return:
        """

        api = copy.copy(self.grafana_api)
        api.api_variants = dict(self.grafana_api.api_variants)
        api.datasources = list(self.grafana_api.datasources)
        api.request_timeout = timeout
        api.deadline = deadline
        api.clock = clock.monotonic
        # GrafanaAPI's own 5xx retries sleep without looking at the budget: they raise at once, the engine retries.
        api.retry_timeout = 0
        api.retry_sleep_time = 0
        if budget is not None:
            # Small budgets (tests, the library) get proportionally smaller minimum request times.
            api.min_request_seconds = min(GrafanaAPI.MIN_REQUEST_SECONDS, budget * 0.05)
        return api

    def preflight_checks(self, options: SnapshotOptions) -> list[PreflightCheck]:
        """
        One gate check: connectivity, authentication, the Grafana version and the identity's permissions, in this order,
        the first failure reported with its message.

        :param options:
        :return:
        """

        def run(ctx: Any) -> PreflightResult:
            try:
                return PreflightResult.passed(self.preflight(options, ctx.clock))
            except GrafanaPreflightProblem as error_inst:
                return PreflightResult.failed(str(error_inst))

        return [PreflightCheck(PREFLIGHT_CHECK_ID, area="access", lane="gate", stage="gate", run=run,
                               title="Grafana connectivity, credentials, version and permissions",
                               permission="Viewer on the folders, data source query, alerting read")]

    @staticmethod
    def preflight_record(report: Any) -> dict[str, Any]:
        """
        The manifest keeps the gate check's result: version, commit, database, masked identity, permissions, warnings.

        :param report:
        :return:
        """

        return dict(report.results[PREFLIGHT_CHECK_ID].data)

    def manifest_fields(self, options: SnapshotOptions, baseline: dict[str, Any] | None, preflight: dict[str, Any]) -> dict[str, Any]:
        """
        The Grafana keys of a new manifest.

        :param options:
        :param baseline:
        :param preflight:
        :return:
        """

        return {"namespace": self.grafana_api.namespace,
                "grafana": {"version": preflight.get("version"), "commit": preflight.get("commit"), "database": preflight.get("database")},
                "horey_grafana_api_version": __version__, "api_variants": {},
                "scope": baseline.get("scope") if baseline else {"dashboard_uids": options.dashboard_uids, "folder_uids": options.folder_uids,
                                                                  "tags": options.tags},
                "plan": {"dashboards": None, "alert_rules": None}, "query_counts": {}, "warnings": list(preflight.get("warnings") or [])}

    def capture_phases(self, ctx: Any) -> list[Phase]:
        """
        The Grafana phases of one call.

        :param ctx:
        :return:
        """

        return GrafanaCapture(self, ctx).phases()

    def capture_progress(self, ctx: Any) -> None:
        """
        The API variants and the progress per item type.

        :param ctx:
        :return:
        """

        GrafanaCapture(self, ctx).sync_progress()

    def finish_capture(self, ctx: Any) -> None:
        """
        dashboards/list.json, then the counts, errors and query counts.

        :param ctx:
        :return:
        """

        capture = GrafanaCapture(self, ctx)
        capture.write_dashboard_list()
        capture.summarize_items()

    def preflight(self, options: SnapshotOptions, clock: Any) -> dict[str, Any]:
        """
        Connectivity, authentication, the Grafana version and the identity's permissions, before anything is created.

        :param options:
        :param clock: the snapshotter's
        :return: {"version", "commit", "database", "identity", "permissions", "warnings"}
        """

        api = self.configure_client(options.request_timeout_seconds, None, clock)
        host = self.identity().server_host
        configuration = f"configuration {self.configuration_name}" if self.configuration_name else "the configuration"
        try:
            health = api.get_server_health()
        except requests.Timeout as error_inst:
            raise GrafanaPreflightProblem(f"Grafana at {host} did not answer within {options.request_timeout_seconds:g} s: check the address in {configuration} "
                                 f"(use a stable DNS name such as the load balancer's, not a task IP), the network path and the security "
                                 f"groups (Grafana's side must accept this host's egress address)") from error_inst
        except requests.ConnectionError as error_inst:
            raise GrafanaPreflightProblem(f"Could not connect to Grafana at {host}: check the address in {configuration}, DNS, the network path and "
                                 f"the security groups ({type(error_inst).__name__})") from error_inst
        except GrafanaAPIError as error_inst:
            raise GrafanaPreflightProblem(f"Grafana at {host} answered {error_inst.status_code} to /api/health: is the address a Grafana server?") from error_inst
        version = parse_version(health.get("version"))
        if (version is None or version < MIN_GRAFANA_VERSION) and not options.allow_unsupported_version:
            raise GrafanaPreflightProblem(f"Grafana {health.get('version')} at {host} is not supported: snapshots support Grafana "
                                 f"{'.'.join(map(str, MIN_GRAFANA_VERSION))} and later. Pass allow_unsupported_version=True to try anyway")
        try:
            user = api.get("user", old_style=True)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 401:
                raise GrafanaPreflightProblem(f"Grafana at {host} rejected the credentials of {configuration} (401): check the user and password "
                                     f"or the token, and that the user exists") from error_inst
            if error_inst.status_code == 403:
                raise GrafanaPreflightProblem(f"The identity of {configuration} is not allowed to sign in to Grafana at {host} (403)") from error_inst
            raise GrafanaPreflightProblem(f"Grafana at {host} answered {error_inst.status_code} to /api/user") from error_inst
        permissions, warnings = self._check_permissions(api, options, configuration)
        return {"version": health.get("version"), "commit": health.get("commit"), "database": health.get("database"),
                "identity": mask_identity(user.get("login") if isinstance(user, dict) else None), "permissions": permissions,
                "warnings": warnings, "checked": utc_now_iso()}

    @staticmethod
    def _check_permissions(api: GrafanaAPI, options: SnapshotOptions, configuration: str) -> tuple[dict[str, Any], list[str]]:  # pylint: disable= too-many-locals
        """
        The actions the snapshot needs, from /api/access-control/user/permissions; where that is not answered, probes.

        :param api:
        :param options:
        :param configuration:
        :return: ({action: bool}, warnings)
        """

        warnings: list[str] = []
        try:
            granted = api.get("access-control/user/permissions", old_style=True)
            actions = set(granted) if isinstance(granted, dict) else set()
            source = "access-control"
        except GrafanaAPIError:
            actions, source = set(), "probes"
        permissions: dict[str, Any] = {"source": source}
        if source == "probes":
            probes = (("dashboards:read", "search", {"type": "dash-db", "limit": 1}), ("alert.rules:read", "prometheus/grafana/api/v1/rules", None))
            for action, path, params in probes:
                try:
                    api.get(path, old_style=True, params=params)
                    actions.add(action)
                except GrafanaAPIError as error_inst:
                    if error_inst.status_code != 403:
                        actions.add(action)
            actions.add("datasources:query")
            warnings.append("Grafana did not list the identity's permissions: checked with probes; data source query permission is not checked")
        missing = []
        for action, description, needed_by in REQUIRED_PERMISSIONS:
            permissions[action] = action in actions
            if action not in actions and (needed_by == "always" or getattr(options, needed_by)):
                missing.append(f"{description} ({action})")
        if "datasources:read" not in actions and source == "access-control":
            warnings.append("The identity lacks datasources:read: data source settings and health checks may be recorded as capture errors")
        if missing:
            hint = " Pass include_alerting=False to snapshot without alerting." if any("alert" in item for item in missing) else ""
            raise GrafanaPreflightProblem(f"The identity of {configuration} is not allowed to {', '.join(missing)} (403). Grant Viewer on the folders "
                                 f"(or org-wide), data source query permission and alerting read.{hint}")
        return permissions, warnings
