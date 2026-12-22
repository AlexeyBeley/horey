"""
The preflight checks of the OpenSearch REST snapshot provider: before anything is written, every access the capture
needs is proven with a minimal request.

    gate      opensearch.access: the connection, the credentials, the version (and the server's time, for the engine's
              clock check)
    rest lane one check per route the capture reads (cluster, indices, data, ISM, alerting, notifications, security,
              Dashboards, backups) and the profile's fields in the newest data index's mapping

Outcomes: 404 / 400 (an unknown route, a plugin not installed) is not_available and does not block; 401, 403, 5xx,
timeouts, connection errors and answers that are not JSON fail the check. Each check names the permission it needs and
a fix. FGAC role names in the fixes are the predefined ones; verify them against the OpenSearch security documentation
of the cluster's version.
"""

import dataclasses
import email.utils
import fnmatch
import re
from typing import Any, Callable

import requests

from horey.opensearch_api.opensearch_api import OpensearchAPIError, OpensearchReadOnlyError
from horey.opensearch_api.snapshot_capture import SAVED_OBJECT_TYPES
from horey.opensearch_api.snapshot_fingerprint import cluster_info, field_types, system_index
from horey.opensearch_api.snapshot_rules import MIN_OPENSEARCH_VERSION, parse_opensearch_version
from horey.snapshot_contract.model import PreflightCheck, PreflightResult
from horey.snapshot_contract.sanitize import mask_identity, sanitize_message

GATE_CHECK = "opensearch.access"
CHECK_TIMEOUT_SECONDS = 10
NOT_AVAILABLE_STATUS_CODES = (400, 404, 405, 501)
AGGREGATABLE_TYPES = ("keyword", "long", "integer", "short", "byte", "double", "float", "half_float", "scaled_float", "date", "date_nanos", "boolean",
                      "ip", "constant_keyword", "unsigned_long", "wildcard")
MONITOR_PERMISSION = "alerting_read_access (cluster:admin/opendistro/alerting/monitor/get, monitor/search)"
SECURITY_PERMISSION = "security_rest_api_access, or the endpoint permission restapi:admin/{endpoint}"
# OpenSearch security errors name the user: "... and User [name=<user>, backend_roles=[...], ...]".
SECURITY_USER_REGEX = re.compile(r"(User \[name=)([^,\]\s]+)")


def masked_excerpt(text: str) -> str:
    """
    An error excerpt with the user name of security errors masked.
    """

    return SECURITY_USER_REGEX.sub(lambda match: f"{match.group(1)}{mask_identity(match.group(2))}", text)


@dataclasses.dataclass(frozen=True)
class RestRead:
    """
    One lane check: a request (method, path, params, body; or a function of the client), its area, the permission.
    """

    check_id: str
    area: str
    title: str
    permission: str
    path: str = ""
    params: dict[str, str] | None = None
    method: str = "GET"
    body: Any = None
    run: Callable[[Any], Any] | None = None


def outcome_of(error: BaseException, request: str, host: str) -> PreflightResult:
    """
    The result of a failed request.
    """

    if isinstance(error, OpensearchAPIError):
        excerpt = masked_excerpt(error.body_excerpt)[:200]
        if error.status_code in NOT_AVAILABLE_STATUS_CODES:
            return PreflightResult.not_available(f"{request}: HTTP {error.status_code} ({excerpt})", error.status_code, request)
        return PreflightResult.failed(f"{request}: HTTP {error.status_code} ({excerpt})", error.status_code, request)
    if isinstance(error, requests.Timeout):
        return PreflightResult.failed(f"{request}: OpenSearch at {host} did not answer in time", request=request)
    if isinstance(error, requests.ConnectionError):
        return PreflightResult.failed(f"{request}: could not connect to OpenSearch at {host}", request=request)
    if isinstance(error, OpensearchReadOnlyError):
        return PreflightResult.failed(f"{request}: refused by the read-only client ({error})", request=request)
    return PreflightResult.failed(f"{request}: {type(error).__name__}: {sanitize_message(str(error))}", request=request)


class OpenSearchPreflight:
    """
    The checks of one provider and options.
    """

    def __init__(self, provider: Any, options: Any) -> None:
        self.provider = provider
        self.options = options
        self.host = provider.identity().server_host
        self.patterns = ",".join(options.data_patterns)

    def client(self, ctx: Any) -> Any:
        """
        A client for one check: the check's timeout, no deadline (the runner times the checks), no retries.
        """

        return self.provider.configure_client(min(float(self.options.request_timeout_seconds), CHECK_TIMEOUT_SECONDS), None, ctx.clock)

    def checks(self) -> list[PreflightCheck]:
        """
        The gate check, then the lane checks.
        """

        configuration = self.provider.configuration_text
        checks = [PreflightCheck(GATE_CHECK, area="access", lane="gate", stage="gate", title="OpenSearch connection, credentials and version",
                                 run=self.gate, permission="the user of the configuration, any role",
                                 fix=f"Check the address and credentials of {configuration}; the domain's access policy must admit this host's "
                                     f"egress address")]
        for read in self.reads():
            fix = f"Map the user of {configuration} to a role granting {read.permission}"
            checks.append(PreflightCheck(read.check_id, area=read.area, lane="rest", title=read.title, run=self.lane(read), permission=read.permission,
                                         fix=fix))
        if self.options.data_patterns and self.options.snapshot_profile.timestamp_field:
            checks.append(PreflightCheck("opensearch.data.fields", area="data", lane="rest", title="The profile's fields exist in the newest data index",
                                         run=self.fields, permission="indices:admin/mappings/get on the data indices",
                                         fix="Correct the profile's timestamp_field, fingerprint_fields and job_id_field (aggregatable types: a "
                                             "keyword sub-field of a text field)"))
        return checks

    def reads(self) -> list[RestRead]:  # pylint: disable= too-many-locals
        """
        The lane checks' requests.
        """

        monitor = "cluster_monitor"
        reads = [RestRead("opensearch.cluster.health", "cluster", "_cluster/health", monitor, "_cluster/health"),
                 RestRead("opensearch.cluster.settings", "cluster", "_cluster/settings", monitor, "_cluster/settings", {"flat_settings": "true"}),
                 RestRead("opensearch.cluster.nodes", "cluster", "_nodes", monitor, "_nodes/plugins,jvm,os"),
                 RestRead("opensearch.cluster.nodes_stats", "cluster", "_nodes/stats", monitor, "_nodes/stats/jvm"),
                 RestRead("opensearch.cluster.plugins", "cluster", "_cat/plugins", monitor, "_cat/plugins", {"format": "json"}),
                 RestRead("opensearch.cluster.shards", "cluster", "_cat/shards", monitor, "_cat/shards", {"format": "json", "h": "index"}),
                 RestRead("opensearch.cluster.allocation", "cluster", "_cat/allocation", monitor, "_cat/allocation", {"format": "json"}),
                 RestRead("opensearch.cluster.tasks", "cluster", "_tasks", monitor, "_tasks"),
                 RestRead("opensearch.cluster.pending_tasks", "cluster", "_cluster/pending_tasks", monitor, "_cluster/pending_tasks"),
                 RestRead("opensearch.indices.list", "indices", "_cat/indices", "cluster_monitor, indices_monitor", "_cat/indices",
                          {"format": "json", "h": "index"}),
                 RestRead("opensearch.indices.templates", "indices", "_index_template", "indices:admin/index_template/get", "_index_template"),
                 RestRead("opensearch.indices.component_templates", "indices", "_component_template", "cluster:admin/component_template/get",
                          "_component_template"),
                 RestRead("opensearch.indices.legacy_templates", "indices", "_template", "indices:admin/template/get", "_template"),
                 RestRead("opensearch.indices.data_streams", "indices", "_data_stream", "indices:admin/data_stream/get", "_data_stream"),
                 RestRead("opensearch.ism.policies", "ism", "ISM policies", "index_management_read_access (cluster:admin/opendistro/ism/policy/search)",
                          "_plugins/_ism/policies", {"size": "1"}),
                 RestRead("opensearch.ism.explain", "ism", "ISM explain of one index", "cluster:admin/opendistro/ism/managedindex/explain",
                          run=self.explain_one),
                 RestRead("opensearch.ism.rollups", "ism", "Rollup jobs", "cluster:admin/opendistro/rollup/search", "_plugins/_rollup/jobs"),
                 RestRead("opensearch.ism.transforms", "ism", "Transform jobs", "cluster:admin/opendistro/transform/get_transforms", "_plugins/_transform"),
                 RestRead("opensearch.ism.snapshot_management", "ism", "Snapshot management policies", "cluster:admin/opensearch/snapshot_management/policy/search",
                          "_plugins/_sm/policies"),
                 RestRead("opensearch.alerting.monitors", "alerting", "Monitors search", MONITOR_PERMISSION, "_plugins/_alerting/monitors/_search",
                          method="POST", body={"size": 1, "query": {"match_all": {}}}),
                 RestRead("opensearch.alerting.monitor", "alerting", "One monitor and its dry run", "alerting_full_access "
                          "(cluster:admin/opendistro/alerting/monitor/execute)", run=self.monitor_and_dry_run),
                 RestRead("opensearch.alerting.alerts", "alerting", "Alerts", "cluster:admin/opendistro/alerting/alerts/get",
                          "_plugins/_alerting/monitors/alerts", {"size": "1"}),
                 RestRead("opensearch.alerting.workflows", "alerting", "Workflows", "cluster:admin/opensearch/alerting/workflow/get",
                          "_plugins/_alerting/workflows"),
                 RestRead("opensearch.alerting.findings", "alerting", "Findings", "cluster:admin/opensearch/alerting/findings/get",
                          "_plugins/_alerting/findings/_search"),
                 RestRead("opensearch.notifications.configs", "notifications", "Notification channels", "notifications_read_access "
                          "(cluster:admin/opensearch/notifications/configs/get)", "_plugins/_notifications/configs", {"max_items": "1"}),
                 RestRead("opensearch.notifications.features", "notifications", "Notification features", "cluster:admin/opensearch/notifications/features",
                          "_plugins/_notifications/features"),
                 RestRead("opensearch.security.authinfo", "security", "Security authinfo", "any authenticated user", "_plugins/_security/authinfo"),
                 RestRead("opensearch.dashboards.status", "dashboards", "Dashboards status", "a Dashboards user", "_dashboards/api/status")]
        for name in ("roles", "rolesmapping", "internalusers", "tenants", "actiongroups"):
            reads.append(RestRead(f"opensearch.security.{name}", "security", f"Security API {name}", SECURITY_PERMISSION.format(endpoint=name),
                                  f"_plugins/_security/api/{name}"))
        for object_type in SAVED_OBJECT_TYPES:
            reads.append(RestRead(f"opensearch.dashboards.{object_type}", "dashboards", f"Dashboards saved objects {object_type}",
                                  "kibana_user (read on the tenant's .kibana index)", "_dashboards/api/saved_objects/_find",
                                  {"type": object_type, "per_page": "1"}))
        reads.append(RestRead("opensearch.backups.snapshots", "backups", "Snapshot repositories and one repository's snapshots",
                              "cluster:admin/snapshot/get, cluster:admin/repository/get", run=self.snapshots))
        if self.patterns:
            reads += [RestRead("opensearch.data.settings", "indices", "Settings of the data indices", "indices_monitor", f"{self.patterns}/_settings",
                               {"ignore_unavailable": "true", "flat_settings": "true"}),
                      RestRead("opensearch.data.mapping", "indices", "Mappings of the data indices", "indices:admin/mappings/get", f"{self.patterns}/_mapping",
                               {"ignore_unavailable": "true"}),
                      RestRead("opensearch.data.stats", "indices", "Stats of the data indices", "indices_monitor", f"{self.patterns}/_stats/docs",
                               {"ignore_unavailable": "true"}),
                      RestRead("opensearch.data.aliases", "indices", "Aliases of the data indices", "indices:admin/aliases/get", f"{self.patterns}/_alias",
                               {"ignore_unavailable": "true"}),
                      RestRead("opensearch.data.count", "data", "Count on the data indices", "read on the data indices", f"{self.patterns}/_count",
                               {"ignore_unavailable": "true"}, "POST", {"query": {"match_all": {}}}),
                      RestRead("opensearch.data.search", "data", "Search on the data indices", "read on the data indices", f"{self.patterns}/_search",
                               {"ignore_unavailable": "true", "max_concurrent_shard_requests": "1"}, "POST", {"size": 0, "track_total_hits": False})]
        return reads

    # ---- runs ----

    def gate_failure(self, error: BaseException, timeout: float) -> PreflightResult:
        """
        The gate's result of a failed GET /.
        """

        configuration = self.provider.configuration_text
        if isinstance(error, OpensearchAPIError) and error.status_code == 401:
            return PreflightResult.failed(f"OpenSearch at {self.host} rejected the credentials of {configuration} (401): check the user and "
                                          f"password, and that the user exists in the internal user database", 401, "GET /")
        if isinstance(error, OpensearchAPIError) and error.status_code == 403:
            return PreflightResult.failed(f"The user of {configuration} is not allowed in at {self.host} (403): map it to a role with "
                                          f"cluster_monitor", 403, "GET /")
        if isinstance(error, requests.Timeout):
            return PreflightResult.failed(f"OpenSearch at {self.host} did not answer within {timeout:g} s: the domain's access policy must admit this "
                                          f"host's egress address, and the network path must be open", request="GET /")
        if isinstance(error, requests.ConnectionError):
            return PreflightResult.failed(f"Could not connect to OpenSearch at {self.host}: check the address in {configuration}, DNS and TLS "
                                          f"({type(error).__name__})", request="GET /")
        if isinstance(error, ValueError):
            return PreflightResult.failed(f"{self.host} did not answer GET / with JSON: is the address an OpenSearch endpoint?", request="GET /")
        return outcome_of(error, "GET /", self.host)

    def gate(self, ctx: Any) -> PreflightResult:
        """
        GET /: the connection, the credentials, the version; the server's time for the engine's clock check.
        """

        api = self.client(ctx)
        try:
            response = api.send("GET", "")
            info = response.json()
        except (OpensearchAPIError, requests.RequestException, ValueError) as error_inst:
            return self.gate_failure(error_inst, api.request_timeout)
        cluster = cluster_info(info)
        version = parse_opensearch_version(cluster["version"].get("number"))
        if (version is None or version < MIN_OPENSEARCH_VERSION) and not self.options.allow_unsupported_version:
            return PreflightResult.failed(f"OpenSearch {cluster['version'].get('number')} at {self.host} is not supported: snapshots support "
                                          f"{'.'.join(map(str, MIN_OPENSEARCH_VERSION))} and later (allow_unsupported_version=True to try anyway)",
                                          request="GET /")
        date = (getattr(response, "headers", None) or {}).get("Date")
        server_time = email.utils.parsedate_to_datetime(date).isoformat() if date else None
        return PreflightResult.passed({"cluster": {**{key: cluster["version"].get(key) for key in ("distribution", "lucene_version")},
                                                   "version": cluster["version"].get("number"), "cluster_name": cluster["cluster_name"],
                                                   "cluster_uuid": cluster["cluster_uuid"]}, "server_time": server_time, "endpoint": self.host})

    def lane(self, read: RestRead) -> Callable[[Any], PreflightResult]:
        """
        A lane check's run.
        """

        def run(ctx: Any) -> PreflightResult:
            api = self.client(ctx)
            request = f"{read.method} {read.path}" if read.path else read.title
            try:
                result = read.run(api) if read.run is not None else api.get_json(read.path, read.params, read.method, read.body)
            except Exception as error_inst:  # pylint: disable= broad-exception-caught
                return outcome_of(error_inst, request, self.host)
            if isinstance(result, PreflightResult):
                return result
            return PreflightResult.passed()

        return run

    @staticmethod
    def first_index(api: Any) -> str | None:
        """
        The first non-system index, None without one.
        """

        names = sorted(row.get("index") for row in api.get_json("_cat/indices", {"format": "json", "h": "index"}) if not system_index(str(row.get("index"))))
        return names[0] if names else None

    def explain_one(self, api: Any) -> Any:
        """
        The ISM explain of one index.
        """

        index = self.first_index(api)
        if index is None:
            return PreflightResult.passed(message="no index")
        return api.get_json(f"_plugins/_ism/explain/{index}")

    @staticmethod
    def monitor_and_dry_run(api: Any) -> Any:
        """
        One monitor and its dry run.
        """

        hits = (api.get_json("_plugins/_alerting/monitors/_search", method="POST", body={"size": 1, "query": {"match_all": {}}}).get("hits") or {}).get("hits") or []
        if not hits:
            return PreflightResult.passed(message="no monitor")
        monitor_id = hits[0].get("_id")
        api.get_json(f"_plugins/_alerting/monitors/{monitor_id}")
        return api.get_json(f"_plugins/_alerting/monitors/{monitor_id}/_execute", {"dryrun": "true"}, method="POST", body={})

    @staticmethod
    def snapshots(api: Any) -> Any:
        """
        The repositories and the snapshots of the automated one (else of the first).
        """

        repositories = sorted(api.get_json("_snapshot"))
        if not repositories:
            return PreflightResult.passed(message="no snapshot repository")
        automated = [name for name in repositories if name.startswith("cs-automated")]
        return api.get_json(f"_snapshot/{(automated or repositories)[0]}/_all")

    def fields(self, ctx: Any) -> PreflightResult:
        """
        The profile's timestamp field (a date), fingerprint and job id fields (aggregatable) in the newest data index.
        """

        api = self.client(ctx)
        profile = self.options.snapshot_profile
        try:
            names = sorted(row.get("index") for row in api.get_json("_cat/indices", {"format": "json", "h": "index"})
                           if any(fnmatch.fnmatchcase(str(row.get("index")), pattern) for pattern in self.options.data_patterns))
            if not names:
                return PreflightResult.failed(f"No index matches {self.patterns}: check the profile's index_patterns")
            mapping = api.get_json(f"{names[-1]}/_mapping").get(names[-1], {}).get("mappings") or {}
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            return outcome_of(error_inst, "the newest data index's mapping", self.host)
        types = field_types(mapping)
        problems = []
        if types.get(str(profile.timestamp_field), "").split("_")[0] != "date":
            problems.append(f"timestamp_field {profile.timestamp_field} is {types.get(str(profile.timestamp_field), 'missing')}, not a date")
        for field in [*profile.fingerprint_fields, *([profile.job_id_field] if profile.job_id_field else [])]:
            if types.get(field) not in AGGREGATABLE_TYPES:
                problems.append(f"{field} is {types.get(field, 'missing')}, not aggregatable")
        if problems:
            return PreflightResult.failed(f"In {names[-1]}: {'; '.join(problems)}")
        return PreflightResult.passed({"index": names[-1]})


def preflight_record(report: Any) -> dict[str, Any]:
    """
    What the manifest keeps of a passed preflight: the cluster (the gate's), the server's time, every check's outcome,
    the routes not available and the warnings.
    """

    results = report.results
    gate = results.get(GATE_CHECK)
    return {"cluster": dict((gate.data if gate else {}).get("cluster") or {}), "server_time": (gate.data if gate else {}).get("server_time"),
            "outcomes": {check_id: result.outcome for check_id, result in sorted(results.items()) if check_id.startswith("opensearch.")},
            "not_available": sorted(check_id for check_id, result in results.items() if check_id.startswith("opensearch.") and result.outcome == "not_available"),
            "warnings": [f"[{check_id}] {result.message}" for check_id, result in sorted(results.items())
                         if check_id.startswith("opensearch.") and result.outcome == "warning"]}
