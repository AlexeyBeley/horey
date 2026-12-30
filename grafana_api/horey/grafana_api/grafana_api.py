"""
Grafana api
"""
# pylint: disable= too-many-lines

import copy
import json
import re
import time
from typing import Any, Callable, Iterator, TypeVar

import requests
from horey.h_logger import get_logger
from horey.grafana_api.grafana_api_configuration_policy import (
    GrafanaAPIConfigurationPolicy,
)
from horey.grafana_api.alert_rule import AlertRule
from horey.grafana_api.dashboard import Dashboard
from horey.grafana_api.data_source import DataSource

from horey.grafana_api.folder import Folder
from horey.grafana_api.grafana_object import GrafanaObject
from horey.grafana_api.notification_policy import NotificationPolicyTree
from horey.grafana_api.receiver import Receiver
from horey.grafana_api.template_variables import (
    ALL_VALUE,
    VALIDATED_VARIABLE_TYPES,
    TemplateVariables,
    datasource_kind,
    normalize_cloudwatch_logs_query,
    parse_custom_query,
    validate_current,
)
from horey.snapshot_contract.timeutil import check_time_range, parse_time, to_iso, to_query_time
from horey.replacement_engine.replacement_engine import ReplacementEngine

logger = get_logger()

ReturnType = TypeVar("ReturnType")


class GrafanaAPIError(RuntimeError):
    """
    Grafana API returned an unexpected status code.
    request_path is the relative path: the full URL may hold credentials, it is never logged or put in errors.
    """

    def __init__(self, status_code: int, response_text: str, method: str, request_path: str):
        self.status_code = status_code
        self.response_text = response_text
        self.method = method
        self.request_path = request_path
        super().__init__(f"Request to grafana api returned an error {status_code}, the response is:\n{response_text}")


class GrafanaDeadlineError(TimeoutError):
    """
    The request was not sent, or was cut, because GrafanaAPI.deadline is (almost) reached: nothing failed on the Grafana
    side, the work can be done later.
    """


class GrafanaQueryError(ValueError):
    """
    Grafana refused to run queries (e.g. an alert rule evaluation answered 400). str() is cut for the MCP outputs,
    full_message is the whole message.
    """

    def __init__(self, message: str, full_message: str):
        self.full_message = full_message
        super().__init__(message)


class GrafanaAPI:  # pylint: disable= too-many-instance-attributes
    """
    API to work with Grafana 8 API
    """

    RETRY_STATUS_CODES = (500, 502, 503, 504)
    ALERT_RULE_WRITE_ATTEMPTS = 3
    ALERT_REDUCERS = ("last", "mean", "min", "max", "sum", "count")
    ALERT_REDUCE_MODES = (None, "dropNN", "replaceNN")
    ALERT_RANGE_EVALUATOR_TYPES = ("within_range", "outside_range", "within_range_included", "outside_range_included")
    ALERT_THRESHOLD_EVALUATOR_TYPES = ("gt", "lt", "eq", "ne", "gte", "lte") + ALERT_RANGE_EVALUATOR_TYPES
    SNS_TOPIC_ARN_REGEX = re.compile(r"^arn:(aws|aws-cn|aws-us-gov):sns:([a-z0-9-]+):(\d{12}):([A-Za-z0-9_-]{1,256}(\.fifo)?)$",
                                     re.ASCII)
    IAM_ROLE_ARN_REGEX = re.compile(r"^arn:(aws|aws-cn|aws-us-gov):iam::\d{12}:role/[\w+=,.@/-]+$", re.ASCII)
    EXPRESSION_DATASOURCE = {"uid": "__expr__", "type": "__expr__", "name": "Expression"}
    EXPRESSION_TYPES = ("math", "reduce", "resample", "threshold", "classic_conditions", "sql")
    CLOUDWATCH_STATISTICS = ("Average", "Maximum", "Minimum", "Sum", "SampleCount")
    # The default notification policy tree of the RoutingTree resource.
    ROUTING_TREE_NAME = "user-defined"
    # Accepted as the default tree's name too (pkg/services/ngalert/models/notifications.go DefaultRoutingTreeNameAlias).
    ROUTING_TREE_NAME_ALIAS = "default"
    # How /api/v1/provisioning/contact-points returns secure settings.
    PROVISIONING_SECRET_VALUE = "[REDACTED]"
    # API versions tried in order, the first one served is used (cached in api_variants). Grafana 12.2 serves neither
    # folder.grafana.app/v1 nor dashboard.grafana.app/v1, the legacy APIs work on every version.
    FOLDER_API_VERSIONS = ("folder.grafana.app/v1", "folder.grafana.app/v1beta1")
    DASHBOARD_API_VERSIONS = ("dashboard.grafana.app/v1", "dashboard.grafana.app/v1beta1")
    LEGACY_FOLDERS_VARIANT = "legacy:/api/folders"
    LEGACY_DASHBOARDS_VARIANT = "legacy:/api/search"
    LEGACY_PAGE_SIZE = 1000
    # A request is not sent when less than this is left before the deadline.
    MIN_REQUEST_SECONDS = 1.0

    def __init__(self, configuration: GrafanaAPIConfigurationPolicy = None):
        self.dashboards = []
        self.folders = []
        self.datasources = []
        self.namespace: str = "default"
        self.alert_rules: list[AlertRule] = []
        self.receivers: list[Receiver] = []
        # Seconds. 5xx retries of the alert rule, folder and contact point methods.
        self.retry_timeout: int = 60
        self.retry_sleep_time: int = 5
        # The API versions that answered, e.g. {"folders": "folder.grafana.app/v1beta1"}, see FOLDER_API_VERSIONS.
        self.api_variants: dict[str, str] = {}
        # Seconds per request. With a deadline (a clock() value) every request ends before it, else
        # GrafanaDeadlineError is raised.
        self.request_timeout: float = 60
        self.deadline: float | None = None
        self.min_request_seconds: float = self.MIN_REQUEST_SECONDS
        self.clock: Callable[[], float] = time.monotonic

        # A trailing "/" would make the request paths start with "//", which Grafana answers with 404.
        self.base_address = configuration.server_address.rstrip("/")
        # Without the credentials, to build links.
        self.public_address = configuration.server_address.rstrip("/")
        self.token = configuration.token

        if configuration.token is None:
            # No token: basic authentication in the address (generating a token is not implemented).
            # self.generate_token(configuration)
            self.base_address = self.base_address.replace(
                "//", f"//{configuration.user}:{configuration.password}@"
            )

        self.replacement_engine = ReplacementEngine()

    def get(self, request_path, old_style=False, params=None):
        """
        Execute get call
        @param request_path:
        @param old_style: /api/ instead of /apis/
        @param params: URL query parameters
        @return:
        """
        response = self._request("get", request_path, old_style=old_style, params=params)
        logger.info(f"Response.Raw: '{response.raw}'")
        return response.json()

    def post(self, request_path, data, old_style=False, params=None):
        """
        Execute post call
        @param request_path:
        @param data:
        @param old_style: /api/ instead of /apis/
        @param params: URL query parameters
        @return:
        """
        return self._request("post", request_path, data=data, old_style=old_style, params=params,
                             expected=(200, 201, 202)).json()

    def put(self, request_path, data, params=None, old_style: bool = False,  # pylint: disable= too-many-arguments, too-many-positional-arguments
            headers: dict[str, str] | None = None):
        """
        Execute put call
        @param request_path:
        @param data:
        @param params: URL query parameters
        @param old_style: /api/ instead of /apis/
        @param headers: extra request headers, merged over the default ones. Never logged.
        @return:
        """
        return self._request("put", request_path, data=data, old_style=old_style, params=params, headers=headers).json()

    def delete(self, request_path, params=None):
        """
        Execute delete call
        @param request_path:
        @param params: URL query parameters
        @return:
        """
        return self._request("delete", request_path, params=params, expected=(200, 202)).json()

    def _request(self, method: str, request_path: str, data: Any = None, old_style: bool = False,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 params: dict[str, Any] | None = None, expected: tuple[int, ...] = (200, 201),
                 headers: dict[str, str] | None = None) -> requests.Response:
        """
        Send the request, raise GrafanaAPIError on an unexpected status code.

        :param method: get, post, put or delete
        :param request_path: relative path. Errors and logs get only it, the full URL may hold credentials.
        :param data: JSON body of post and put.
        :param old_style: /api/ instead of /apis/
        :param params: URL query parameters, sent with requests' params.
        :param expected: accepted status codes
        :param headers: extra request headers, merged over the default ones. Never logged: they may hold credentials.
        :return:
        """

        default_headers = {"Content-Type": "application/json"}
        if self.token is not None:
            default_headers["Authorization"] = f"Bearer {self.token}"
        headers = {**default_headers, **(headers or {})}
        timeout = self.request_timeout
        if self.deadline is not None:
            remaining = self.deadline - self.clock()
            if remaining < self.min_request_seconds:
                raise GrafanaDeadlineError(f"Not sending {method.upper()} {request_path.lstrip('/')}: the time budget is used up")
            timeout = min(timeout, remaining)
        kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout, "params": params}
        if method in ["post", "put"]:
            kwargs["data"] = json.dumps(data)
        try:
            response = getattr(requests, method)(self.create_request(request_path, old_style=old_style), **kwargs)
        except requests.Timeout as error_inst:
            if timeout < self.request_timeout:
                raise GrafanaDeadlineError(f"{method.upper()} {request_path.lstrip('/')} was cut by the time budget") from error_inst
            raise
        if response.status_code not in expected:
            raise GrafanaAPIError(response.status_code, response.text, method.upper(), request_path.lstrip("/"))
        return response

    def get_paginated_items(self, request_path: str, params: dict[str, Any] | None = None,
                            page_size: int = 500) -> list[dict[str, Any]]:
        """
        All items of a Kubernetes style list: GET with limit, following metadata.continue until it is empty.

        :param request_path: e.g. folder.grafana.app/v1/namespaces/default/folders
        :param params: more URL query parameters, e.g. {"labelSelector": ...}
        :param page_size: limit per request
        :return: the items of all the pages
        """

        return list(self.iterate_paginated_items(request_path, params=params, page_size=page_size))

    def iterate_paginated_items(self, request_path: str, params: dict[str, Any] | None = None,
                                page_size: int = 500) -> Iterator[dict[str, Any]]:
        """
        get_paginated_items one page at a time: only one page is held in memory.

        :param request_path:
        :param params:
        :param page_size:
        :return:
        """

        continue_token = None
        while True:
            page_params = {"limit": page_size, **(params or {})}
            if continue_token:
                page_params["continue"] = continue_token
            response = self.get(request_path, params=page_params)
            yield from response.get("items") or []
            next_continue_token = (response.get("metadata") or {}).get("continue")
            if not next_continue_token:
                return
            if next_continue_token == continue_token:
                raise RuntimeError(f"Listing {request_path} returned the same continue token twice")
            continue_token = next_continue_token

    def _negotiated_items(self, kind: str, versions: tuple[str, ...], legacy_lister: Callable[[], list[dict[str, Any]]],
                          transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None, page_size: int = 500) -> list[dict[str, Any]]:
        """
        The items of the first API version served (404 - the next one), the legacy lister last. The variant that answered
        is cached in api_variants[kind], later calls use it directly.

        :param kind: "folders" or "dashboards": the resource name and the api_variants key
        :param versions: App Platform group versions, in order
        :param legacy_lister: returns the items in the App Platform shape
        :param transform: applied to each item while the pages are read
        :param page_size:
        :return:
        """

        legacy_variant = {"folders": self.LEGACY_FOLDERS_VARIANT, "dashboards": self.LEGACY_DASHBOARDS_VARIANT}[kind]
        cached = self.api_variants.get(kind)
        candidates = [cached] if cached else [*versions, legacy_variant]
        transform = transform or (lambda item: item)
        for index, candidate in enumerate(candidates):
            try:
                if candidate == legacy_variant:
                    items = [transform(item) for item in legacy_lister()]
                else:
                    items = [transform(item) for item in self.iterate_paginated_items(
                        f"{candidate}/namespaces/{self.namespace}/{kind}", page_size=page_size)]
            except GrafanaAPIError as error_inst:
                if error_inst.status_code != 404 or index == len(candidates) - 1:
                    raise
                logger.info(f"Grafana does not serve {candidate} {kind} (404), trying the next API")
                continue
            self.api_variants[kind] = candidate
            return items
        raise RuntimeError(f"No {kind} API to try")

    def _call_with_retries(self, description: str, function: Callable[[], ReturnType]) -> ReturnType:
        """
        Call the function, on 500, 502, 503 or 504 sleep retry_sleep_time and retry until retry_timeout seconds
        have passed, then raise TimeoutError. Other errors (4xx too) are raised as is.

        :param description: for the logs and the error, e.g. "get alert rule rule-horey-1"
        :param function: sends the request(s)
        :return: the function's return value
        """

        start_time = time.monotonic()
        slept_time = 0
        while True:
            try:
                return function()
            except GrafanaAPIError as error_inst:
                if error_inst.status_code not in self.RETRY_STATUS_CODES:
                    raise
                if max(time.monotonic() - start_time, slept_time) + self.retry_sleep_time > self.retry_timeout:
                    raise TimeoutError(f"Grafana API {description} did not succeed in {self.retry_timeout} seconds, "
                                       f"last error: {error_inst}") from error_inst
                logger.info(f"Grafana API {description}: {error_inst.method} {error_inst.request_path} returned "
                            f"{error_inst.status_code}, retrying in {self.retry_sleep_time} seconds")
            time.sleep(self.retry_sleep_time)
            slept_time += self.retry_sleep_time

    def provision_organisation(self, org_name):
        """
        Create organisation
        @param org_name:
        @return:
        """
        logger.info(f"Provisioning organisation {org_name}")
        response = self.get("/orgs")
        for org in response:
            if org["name"] == org_name:
                logger.info(f"Found organisation: {response}")
                return org["id"]

        response = self.post("/orgs", {"name": org_name})
        logger.info(f"Provisioned organisation: {response}")
        return response["orgId"]

    def add_user_to_organisation(self, org_id, user):
        """
        Add user to organisation.

        @param org_id:
        @param user:
        @return:
        """
        response = self.get(f"/orgs/{org_id}/users")
        for org in response:
            if org["orgId"] == org_id and org["login"] == user:
                logger.info(f"Found user {user} in organisation: {response}")
                return

        response = self.post(
            f"/orgs/{org_id}/users", {"loginOrEmail": user, "role": "Admin"}
        )
        logger.info(f"Added user {user} to organisation: {response}")

    @staticmethod
    def generate_token():
        """
        Generate connection token and print it
        org_id = "1"
        response = self.post(f"/user/using/{org_id}", {})
        logger.info(response)
        token_name = "org_1"
        response = self.get("/auth/keys")

        for key in response:
            if key["name"] == token_name:
                self.delete(f"/auth/keys/{key['id']}")
        response = self.get(f"/serviceaccounts/search?perpage=10&page=1&query={token_name}")
        #create: response = self.post("/serviceaccounts", {"name": token_name, "role": "Admin"})
        response = self.post("/auth/keys", {"name": token_name, "role": "Admin"})
        logger.info(response)


        @param configuration:
        @return:
        """

        raise NotImplementedError("Todo: fix the code in docstring")

    def create_request(self, request: str, old_style:bool=False):
        """
        Create full request based on relative request
        @param request:
        @return:
        """
        if request.startswith("/"):
            request = request[1:]

        if old_style:
            return f"{self.base_address}/api/{request}"

        return f"{self.base_address}/apis/{request}"

    def init_datasources(self):
        """
        Init Data sources.
        @return:
        """

        ret = self.get("datasources", old_style=True)
        self.datasources = [DataSource(dict_src) for dict_src in ret]
        return self.datasources

    def get_alert_rule_states(self):
        """
        Grafana managed alert rules evaluation state (Prometheus compatible API): rule groups with their rules,
        each with state (firing/pending/inactive), health and the active alert instances.

        @return: list of rule group dicts.
        """

        return self.get("prometheus/grafana/api/v1/rules", old_style=True).get("data", {}).get("groups", [])

    def get_dashboard(self, uid):
        """
        Dashboard by uid, classic API.

        @param uid:
        @return: {"dashboard": dashboard JSON model, "meta": {"url": ..., "folderTitle": ..., ...}}
        """

        return self.get(f"dashboards/uid/{uid}", old_style=True)

    def get_dashboard_url(self, uid=None, dashboard_meta=None):
        """
        Link to a dashboard. No uid - the Grafana base URL.

        @param uid:
        @param dashboard_meta: get_dashboard()["meta"], saves the call.
        @return:
        """

        if uid is None:
            return self.public_address
        if dashboard_meta is None:
            dashboard_meta = self.get_dashboard(uid)["meta"]
        return f"{self.public_address}{dashboard_meta.get('url') or f'/d/{uid}'}"

    def get_datasource(self, uid):
        """
        Data source by uid.

        @param uid:
        @return:
        """

        return self.get(f"datasources/uid/{uid}", old_style=True)

    def query_datasources(self, queries, time_from="now-1h", time_to="now", allow_partial=False):
        """
        Run queries through the data source backends: POST /api/ds/query.

        @param queries: query dicts, each with refId and datasource {"uid": ...} and the data source specific fields.
            Server side expressions: build_expression_query.
        @param time_from: relative ("now-6h", Grafana's own syntax), epoch ms or ISO 8601, see time_utils.
        @param time_to:
        @param allow_partial: when some queries fail Grafana answers an error status (400, or 207) with the results of
            every refId: return that body, the failed refIds carry "error", instead of raising.
        @return: {"results": {refId: {"frames": [...], "error": ...}}}
        """

        body = {"queries": queries, "from": to_query_time(time_from), "to": to_query_time(time_to)}
        try:
            return self.post("ds/query", body, old_style=True)
        except GrafanaAPIError as error_inst:
            payload = self.error_payload(error_inst) if allow_partial else {}
            if isinstance(payload.get("results"), dict):
                return payload
            raise

    @staticmethod
    def error_payload(error_inst: GrafanaAPIError) -> dict[str, Any]:
        """
        The JSON body of an error response.

        :param error_inst:
        :return: {} when it is not a JSON object
        """

        try:
            payload = json.loads(error_inst.response_text)
        except (TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def error_message(error_inst: GrafanaAPIError) -> str:
        """
        The message of an error response: its JSON "message" or "error", else the text, cut to 500 characters.

        :param error_inst:
        :return:
        """

        return GrafanaAPI.full_error_message(error_inst)[:500]

    @staticmethod
    def full_error_message(error_inst: GrafanaAPIError) -> str:
        """
        error_message, not cut.

        :param error_inst:
        :return:
        """

        payload = GrafanaAPI.error_payload(error_inst)
        return str(payload.get("message") or payload.get("error") or error_inst.response_text)

    @staticmethod
    def build_query(datasource, query, ref_id="A", extra=None):
        """
        Query dict for /api/ds/query, the query text placed in the field the data source type expects.

        @param datasource: data source dict, uid and type used.
        @param query: InfluxQL/Flux, SQL, PromQL, LogQL, Lucene...
        @param ref_id:
        @param extra: more data source specific fields, override the generated ones.
        @return:
        """

        datasource_type = datasource.get("type") or ""
        ret = {"refId": ref_id, "datasource": {"uid": datasource["uid"], "type": datasource_type}}
        if datasource_type == "influxdb":
            is_flux = (datasource.get("jsonData") or {}).get("version") == "Flux"
            ret.update({"query": query} if is_flux else {"query": query, "rawQuery": True,
                                                         "resultFormat": "time_series"})
        elif datasource_type in ["prometheus", "loki"]:
            ret["expr"] = query
        elif datasource_type in ["mysql", "postgres", "grafana-postgresql-datasource", "mssql",
                                 "grafana-mysql-datasource"]:
            ret.update({"rawSql": query, "format": "table", "rawQuery": True, "editorMode": "code"})
        else:
            ret["query"] = query
        ret.update(extra or {})
        if datasource_type == "cloudwatch":
            ret = normalize_cloudwatch_logs_query(ret)
        return ret

    @staticmethod
    def build_alert_query_expression(datasource: dict[str, Any], query: str, ref_id: str, relative_time_from: str,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                     relative_time_to: str = "0s", extra: dict[str, Any] | None = None,
                                     source: bool = False) -> dict[str, Any]:
        """
        Alert rule data source query: spec["expressions"][ref_id]. The model is build_query's.

        :param datasource: data source dict, uid and type used.
        :param query: SQL, InfluxQL/Flux, PromQL...
        :param ref_id:
        :param relative_time_from: queried time range start, before now, e.g. "10m".
        :param relative_time_to: time range end, before now, less than relative_time_from.
        :param extra: more data source specific model fields.
        :param source: this expression is the alert condition (non-zero - firing).
        :return:
        """

        if AlertRule.parse_duration(relative_time_from) <= AlertRule.parse_duration(relative_time_to):
            raise ValueError(f"Expression {ref_id}: relative_time_from {relative_time_from!r} must be greater than "
                             f"relative_time_to {relative_time_to!r}")
        ret = {"datasourceUID": datasource["uid"], "relativeTimeRange": {"from": relative_time_from, "to": relative_time_to},
               "model": GrafanaAPI.build_query(datasource, query, ref_id=ref_id, extra=extra)}
        if source:
            ret["source"] = True
        return ret

    @staticmethod
    def build_alert_reduce_expression(ref_id: str, expression_ref: str, reducer: str = "last",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                      mode: str | None = "replaceNN", replace_with_value: float = 0,
                                      source: bool = False) -> dict[str, Any]:
        """
        Alert rule server side reduce expression: series of expression_ref to one number per series.

        :param ref_id:
        :param expression_ref: refId of the reduced expression.
        :param reducer: last, mean, min, max, sum or count.
        :param mode: None - strict, a non-number poisons the result. "dropNN" - non-numbers dropped.
            "replaceNN" - non-numbers replaced with replace_with_value.
        :param replace_with_value:
        :param source: this expression is the alert condition (non-zero - firing).
        :return:
        """

        if reducer not in GrafanaAPI.ALERT_REDUCERS:
            raise ValueError(f"Expression {ref_id}: reducer must be one of {GrafanaAPI.ALERT_REDUCERS}, got {reducer!r}")
        if mode not in GrafanaAPI.ALERT_REDUCE_MODES:
            raise ValueError(f"Expression {ref_id}: mode must be one of {GrafanaAPI.ALERT_REDUCE_MODES}, got {mode!r}")
        model: dict[str, Any] = {"type": "reduce", "expression": expression_ref, "reducer": reducer}
        if mode is not None:
            model["settings"] = {"mode": mode, "replaceWithValue": replace_with_value} if mode == "replaceNN" else {"mode": mode}
        return AlertRule.build_server_side_expression(ref_id, model, source=source)

    @staticmethod
    def build_alert_math_expression(ref_id: str, expression: str, source: bool = False) -> dict[str, Any]:
        """
        Alert rule server side math expression.

        :param ref_id:
        :param expression: math on other expressions' results, e.g. "$B < 1 && $D > 0"
        :param source: this expression is the alert condition (non-zero - firing).
        :return:
        """

        return AlertRule.build_server_side_expression(ref_id, {"type": "math", "expression": expression}, source=source)

    @staticmethod
    def build_alert_threshold_expression(ref_id: str, expression_ref: str, evaluator_type: str, params: list[float],
                                         source: bool = False) -> dict[str, Any]:
        """
        Alert rule server side threshold expression: 1 where expression_ref's value meets the evaluator, else 0.

        :param ref_id:
        :param expression_ref: refId of the checked expression.
        :param evaluator_type: gt, lt, eq, ne, gte, lte - one param.
            within_range, outside_range, within_range_included, outside_range_included - two params.
        :param params: threshold value(s)
        :param source: this expression is the alert condition (non-zero - firing).
        :return:
        """

        if evaluator_type not in GrafanaAPI.ALERT_THRESHOLD_EVALUATOR_TYPES:
            raise ValueError(f"Expression {ref_id}: evaluator_type must be one of "
                             f"{GrafanaAPI.ALERT_THRESHOLD_EVALUATOR_TYPES}, got {evaluator_type!r}")
        params_count = 2 if evaluator_type in GrafanaAPI.ALERT_RANGE_EVALUATOR_TYPES else 1
        if len(params) != params_count or not all(isinstance(param, (int, float)) and not isinstance(param, bool)
                                                  for param in params):
            raise ValueError(f"Expression {ref_id}: evaluator {evaluator_type!r} needs {params_count} number(s), got {params!r}")
        model = {"type": "threshold", "expression": expression_ref,
                 "conditions": [{"evaluator": {"type": evaluator_type, "params": list(params)}}]}
        return AlertRule.build_server_side_expression(ref_id, model, source=source)

    @staticmethod
    def build_sns_integration(topic_arn: str, region: str | None = None, subject: str | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                              message: str | None = None, attributes: dict[str, str] | None = None,
                              role_arn: str | None = None, api_url: str | None = None,
                              disable_resolve_message: bool = False) -> dict[str, Any]:
        """
        Contact point integration publishing the notifications to an Amazon SNS topic, for Receiver.new(title, [...]).
        There are deliberately no access_key and secret_key parameters: Grafana publishes with the default AWS
        credentials chain of the Grafana server (environment, shared config, ECS task role, instance profile), and
        assumes role_arn through STS with them when set. A caller that really needs static keys puts them in
        settings["sigv4"] itself: the Receiver handles them as secrets.
        Saving the contact point does not call AWS: a topic that does not exist is found only when publishing.

        :param topic_arn: arn:<partition>:sns:<region>:<12 digit account id>:<topic name>, FIFO (".fifo") topics too.
        :param region: SNS accepts a publish only in the topic's region. None - the ARN's region. Must equal it.
        :param subject: template, e.g. "{{ .CommonLabels.alertname }}". None - Grafana's default title template.
            SNS cuts it to 100 characters.
        :param message: template, e.g. a JSON document: '{{ coll.Dict "status" .Status | data.ToJSON }}'.
            None - Grafana's default message template.
        :param attributes: SNS message attributes, keys and values are templates.
        :param role_arn: IAM role to assume, e.g. "arn:aws:iam::123456789012:role/role-horey".
        :param api_url: SNS endpoint override, https only.
        :param disable_resolve_message: send no notification when the alerts resolve.
        :return: {"type": "sns", "version": "v1", "disableResolveMessage": ..., "settings": {...}}
        """

        match = GrafanaAPI.SNS_TOPIC_ARN_REGEX.fullmatch(topic_arn) if isinstance(topic_arn, str) else None
        if match is None:
            raise ValueError(f"Invalid SNS topic ARN {topic_arn!r}: expected "
                             f"arn:<aws|aws-cn|aws-us-gov>:sns:<region>:<12 digit account id>:<topic name>")
        topic_region = match.group(2)
        if region is not None and region != topic_region:
            raise ValueError(f"SNS region {region!r} differs from the region {topic_region!r} of the topic ARN "
                             f"{topic_arn!r}: SNS accepts a publish only in the topic's region")
        if role_arn is not None and (not isinstance(role_arn, str) or GrafanaAPI.IAM_ROLE_ARN_REGEX.fullmatch(role_arn) is None):
            raise ValueError(f"Invalid IAM role ARN {role_arn!r}: expected "
                             f"arn:<aws|aws-cn|aws-us-gov>:iam::<12 digit account id>:role/<role name>")
        if api_url is not None and (not isinstance(api_url, str) or not api_url.startswith("https://")):
            raise ValueError("SNS api_url must start with https://")
        for key, value in [("subject", subject), ("message", message)]:
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"SNS {key} must be a non-empty string, None for Grafana's default template")
        if attributes is not None and (not isinstance(attributes, dict) or
                                       not all(isinstance(item, str) for pair in attributes.items() for item in pair)):
            raise ValueError("SNS attributes must be a dict of strings")

        sigv4 = {"region": topic_region}
        if role_arn is not None:
            sigv4["role_arn"] = role_arn
        settings: dict[str, Any] = {"topic_arn": topic_arn, "sigv4": sigv4}
        settings.update({key: value for key, value in [("api_url", api_url), ("subject", subject), ("message", message),
                                                       ("attributes", None if attributes is None else dict(attributes))]
                         if value is not None})
        return {"type": "sns", "version": Receiver.DEFAULT_INTEGRATION_VERSION,
                "disableResolveMessage": disable_resolve_message, "settings": settings}

    @staticmethod
    def iterate_panels(panels):
        """
        Dashboard panels, including the ones nested in collapsed rows.

        @param panels:
        @return:
        """

        for panel in panels or []:
            yield panel
            yield from GrafanaAPI.iterate_panels(panel.get("panels"))

    @staticmethod
    def get_variable_values(dashboard, overrides=None):
        """
        Template variables values: the dashboard's current values, overridden by the given ones. $__all is the
        variable's allValue, a custom variable's options, or the saved options. A query variable at $__all without saved
        options raises ValueError: its values come from its data source, see get_variable_options and
        get_panel_data_details (TemplateVariables with a resolver).

        @param dashboard: dashboard JSON model.
        @param overrides: {name: value or [values]}
        @return: {name: value or [values]}
        """

        return TemplateVariables(dashboard, overrides).values()

    @staticmethod
    def interpolate(text, variables, sql=False):
        """
        Replace $name, ${name}, ${name:format} and [[name]] with the values. Grafana's own $__ macros are kept,
        the data source backend expands them. Format modifiers as in Grafana (csv, pipe, regex, singlequote,
        doublequote, sqlstring, json, raw, text, queryparam), see TemplateVariables, which also formats for CloudWatch.

        @param text: string, or dict/list - interpolated recursively.
        @param variables: {name: value or [values]}
        @param sql: multi values formatted as 'a','b' (quotes escaped) instead of the escaped regex (a|b).
        @return:
        """

        return TemplateVariables(overrides=variables).interpolate(text, "sql" if sql else "influxdb")

    def resolve_datasource(self, datasource_ref, variables):
        """
        Data source dict from a panel/target reference: {"uid": ..., "type": ...}, a uid or name string,
        or a template variable ("${DS}"). "__expr__" is the server side expressions pseudo data source.

        @param datasource_ref:
        @param variables: {name: value} or TemplateVariables
        @return:
        """

        if isinstance(datasource_ref, dict):
            datasource_ref = datasource_ref.get("uid")
        if datasource_ref is None:
            raise ValueError("The panel has no data source, the default data source is not resolved")
        if isinstance(variables, TemplateVariables):
            datasource_ref = variables.single_value(str(datasource_ref), "data source")
        else:
            datasource_ref = self.interpolate(datasource_ref, variables)
        if datasource_ref in AlertRule.EXPRESSION_DATASOURCE_UIDS:
            return dict(self.EXPRESSION_DATASOURCE)
        if not self.datasources:
            self.init_datasources()
        for datasource in self.datasources:
            if datasource_ref in [datasource.dict_src.get("uid"), datasource.dict_src.get("name")]:
                return datasource.dict_src
        raise ValueError(f"Data source not found: {datasource_ref}")

    def get_panel_data(self, dashboard_uid, panel_id, time_from="now-1h", time_to="now", variables=None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                       max_data_points=1000):
        """
        Run a dashboard panel's queries with the dashboard variables.

        @param dashboard_uid:
        @param panel_id:
        @param time_from:
        @param time_to:
        @param variables: {name: value or [values]} overriding the dashboard's current values.
        @param max_data_points:
        @return: (panel dict, queries sent, ds/query response), see get_panel_data_details.
        """

        details = self.get_panel_data_details(dashboard_uid, panel_id, time_from=time_from, time_to=time_to,
                                              variables=variables, max_data_points=max_data_points)
        return details["panel"], details["queries"], details["response"]

    def get_panel_data_details(self, dashboard_uid: str, panel_id: int, time_from: str | int = "now-1h",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                               time_to: str | int = "now", variables: dict[str, Any] | None = None,
                               max_data_points: int = 1000, interval_ms: int | None = None) -> dict[str, Any]:
        """
        Run a dashboard panel's queries with the dashboard variables, formatted for each target's data source
        (TemplateVariables: e.g. CloudWatch dimensions get value lists, InfluxQL escaped regexes, SQL quoted lists).
        Variables at $__all are resolved before any query is sent: allValue, custom options, query variables through
        their data source as get_variable_options does. An unresolvable value raises ValueError, nothing is sent.
        When some targets fail, the results of the others are kept: the failed refIds carry "error".

        :param dashboard_uid:
        :param panel_id:
        :param time_from: see time_utils
        :param time_to:
        :param variables: {name: value or [values]} overriding the dashboard's current values.
        :param max_data_points:
        :param interval_ms: sent as each query's intervalMs. None - not sent, the data source backend decides.
        :return: {"panel", "queries": the queries sent, "response": the /api/ds/query body, "resolved_variables": {name:
            value used}, "warnings": [...]}
        """

        dashboard = self.get_dashboard(dashboard_uid)["dashboard"]
        panel = self.find_panel(dashboard, panel_id, dashboard_uid)
        return self.get_panel_data_for_model(dashboard, panel, time_from=time_from, time_to=time_to,
                                             template=TemplateVariables(dashboard, variables, resolver=self.variable_options_resolver(dashboard)),
                                             max_data_points=max_data_points, interval_ms=interval_ms)

    def get_panel_data_for_model(self, dashboard: dict[str, Any], panel: dict[str, Any], time_from: str | int = "now-1h",  # pylint: disable= too-many-arguments
                                 time_to: str | int = "now", *, template: TemplateVariables | None = None,
                                 max_data_points: int = 1000, interval_ms: int | None = None) -> dict[str, Any]:
        """
        get_panel_data_details for a dashboard model already in memory: nothing is fetched again. Pass the same template
        for every panel of a dashboard: each variable's options are then resolved once per dashboard.

        :param dashboard: dashboard JSON model
        :param panel: one of its panels
        :param time_from: see time_utils
        :param time_to:
        :param template: TemplateVariables of the dashboard. None - a new one with the dashboard's current values.
        :param max_data_points:
        :param interval_ms: sent as each query's intervalMs. None - not sent.
        :return: see get_panel_data_details; resolved_variables are the values this panel used.
        """

        template = template or TemplateVariables(dashboard, resolver=self.variable_options_resolver(dashboard))
        template.used, warnings_before = {}, len(template.warnings)
        queries = self.build_panel_queries(panel, template, max_data_points=max_data_points, interval_ms=interval_ms)
        if not queries:
            raise ValueError(f"Panel {panel.get('id')} has no queries")
        response = self.query_datasources(queries, time_from=time_from, time_to=time_to, allow_partial=True)
        return {"panel": panel, "queries": queries, "response": response, "resolved_variables": dict(template.used),
                "warnings": template.warnings[warnings_before:]}

    def build_panel_queries(self, panel: dict[str, Any], template: TemplateVariables, max_data_points: int = 1000,
                            interval_ms: int | None = None) -> list[dict[str, Any]]:
        """
        The /api/ds/query queries of a panel: hidden targets skipped, the data source of the target else of the panel,
        variables interpolated for that data source type.

        :param panel:
        :param template:
        :param max_data_points:
        :param interval_ms: None - not sent
        :return:
        """

        queries = []
        for target in panel.get("targets") or []:
            if target.get("hide"):
                continue
            datasource = self.resolve_datasource(target.get("datasource") or panel.get("datasource"), template)
            query = template.interpolate_target(target, datasource.get("type"))
            query["datasource"] = {"uid": datasource["uid"], "type": datasource.get("type")}
            query["maxDataPoints"] = max_data_points
            if interval_ms is not None:
                query["intervalMs"] = interval_ms
            queries.append(query)
        return queries

    @staticmethod
    def find_panel(dashboard: dict[str, Any], panel_id: int, dashboard_uid: str) -> dict[str, Any]:
        """
        A panel of a dashboard model, nested in rows too.

        :param dashboard:
        :param panel_id:
        :param dashboard_uid: for the error
        :return:
        """

        for panel in GrafanaAPI.iterate_panels(dashboard.get("panels")):
            if panel.get("id") == panel_id:
                return panel
        raise ValueError(f"Panel {panel_id} not found in dashboard {dashboard_uid}: get the panel ids with get_dashboard")

    def provision_dashboard(self, desired: Dashboard):
        """
        Provision dashboard - create or update based on title.
        @param desired:
        @return:
        """

        folder_uid = self.provision_dashboard_folder(desired)
        if folder_uid is not None:
            desired.metadata["annotations"]["grafana.app/folder"] = folder_uid

        self.init_dashboards()
        for current_dashboard in self.dashboards:
            logger.info(f"Comparing dashboard titles '{current_dashboard.spec['title']}' vs '{desired.spec['title']}'")
            if current_dashboard.spec["title"] == desired.spec["title"]:
                desired.metadata["name"] = current_dashboard.metadata["name"]
                desired.metadata["uid"] = current_dashboard.metadata["uid"]
                return self.update_dashboard_raw(desired.generate_update_request())
        logger.info(f"Going to create new dashboard: title={desired.spec['title']:}")
        return self.create_dashboard_raw(desired.generate_create_request())

    def provision_dashboard_folder(self, desired_dashboard) -> str:
        """
        Provsision folder by title if does not exist.

        :param desired_dashboard:
        :return:
        """

        if desired_dashboard.metadata["annotations"].get("grafana.app/folder") is None:
            return None

        folders = self.init_folders()
        for folder in folders:
            if folder.spec["title"] == desired_dashboard.metadata["annotations"]["grafana.app/folder"]:
                return folder.metadata["name"]
        return self.provision_folder(desired_dashboard.metadata["annotations"]["grafana.app/folder"])

    def create_dashboard_raw(self, dict_dashboard):
        """
        Create the dashboard from raw dict
        @param dict_dashboard:
        @return: None
        """

        self.post("/dashboard.grafana.app/v1beta1/namespaces/default/dashboards", dict_dashboard)
        logger.info(f"Created Dashboard '{dict_dashboard['spec']['title']}'")

    def update_dashboard_raw(self, dict_dashboard, timeout=300, sleep_time=5):
        """
        Create the dashboard from raw dict
        @param dict_dashboard:
        @return: None
        """

        for _ in range(int(timeout/sleep_time)):
            try:
                self.put(f"/dashboard.grafana.app/v1beta1/namespaces/default/dashboards/{dict_dashboard['metadata']['name']}", dict_dashboard)
                logger.info(f"Updated Dashboard '{dict_dashboard['spec']['title']}'")
                return True
            except Exception as inst_err:
                if "50" not in repr(inst_err):
                    raise
                logger.info(f"Got error: {inst_err}. Will retry in {sleep_time} seconds.")
                time.sleep(sleep_time)

        raise TimeoutError(f"Could not update dashboard: {dict_dashboard['metadata']['name']}")

    def provision_datasource(self, datasource: DataSource):
        """
        Provision data source
        @param datasource:
        @return: None
        """
        try:
            self.post("datasources", datasource.generate_create_request())
        except Exception as exception_instance:
            if "data source with the same name already exists" in repr(
                exception_instance
            ):
                self.put(
                    f"datasources/{datasource.id}", datasource.generate_create_request()
                )

    @staticmethod
    def get_next_refid(ref_id):
        """
        Generate next Ref ID. i.e. None, A, B...
        @param ref_id:
        @return:
        """
        if ref_id is None:
            return "A"

        if ref_id == "Z":
            raise NotImplementedError()

        return chr(ord(ref_id) + 1)

    def init_dashboards(self):
        """
        Init dashboards, all the pages, from the first dashboard API served: DASHBOARD_API_VERSIONS, then the legacy
        GET /api/search?type=dash-db (paged), whose hits get the same shape (metadata.name, the folder annotation,
        spec.title and spec.tags). The variant is recorded in api_variants["dashboards"].
        @return:
        """

        self.dashboards = [Dashboard(dict_src) for dict_src in
                           self._negotiated_items("dashboards", self.DASHBOARD_API_VERSIONS, self._legacy_dashboards)]
        return self.dashboards

    def list_dashboard_refs(self) -> list[dict[str, Any]]:
        """
        Every dashboard as {"uid", "title", "folder_uid", "tags"}, sorted by uid, from the API init_dashboards
        negotiates. The App Platform APIs return the whole models: they are read in pages of 100 and reduced at once.

        :return:
        """

        def reference(item: dict[str, Any]) -> dict[str, Any]:
            metadata, spec = item.get("metadata") or {}, item.get("spec") or {}
            return {"uid": metadata.get("name"), "title": spec.get("title"), "tags": list(spec.get("tags") or []),
                    "folder_uid": (metadata.get("annotations") or {}).get(Folder.PARENT_ANNOTATION_KEY) or None}

        refs = self._negotiated_items("dashboards", self.DASHBOARD_API_VERSIONS, self._legacy_dashboards, transform=reference,
                                      page_size=100)
        return sorted((ref for ref in refs if ref["uid"]), key=lambda ref: str(ref["uid"]))

    def _legacy_dashboards(self) -> list[dict[str, Any]]:
        """
        Every dashboard from GET /api/search?type=dash-db, paged, in the App Platform shape.

        :return:
        """

        items: list[dict[str, Any]] = []
        page = 1
        while True:
            hits = self.get("search", old_style=True, params={"type": "dash-db", "limit": self.LEGACY_PAGE_SIZE, "page": page}) or []
            items += [{"metadata": {"name": hit["uid"], "annotations": {Folder.PARENT_ANNOTATION_KEY: hit["folderUid"]} if hit.get("folderUid") else {}},
                       "spec": {"title": hit.get("title"), "tags": list(hit.get("tags") or [])}}
                      for hit in hits if isinstance(hit, dict) and hit.get("uid")]
            if len(hits) < self.LEGACY_PAGE_SIZE:
                return items
            page += 1

    def init_folders(self) -> list[Folder]:
        """
        Init folders, all the pages, from the first folder API served: FOLDER_API_VERSIONS (Grafana 12.2 serves only
        v1beta1), then the legacy GET /api/folders (paged, the nested folders through parentUid). The variant is
        recorded in api_variants["folders"].
        @return:
        """

        self.folders = [Folder(dict_src) for dict_src in
                        self._negotiated_items("folders", self.FOLDER_API_VERSIONS, self._legacy_folders)]
        return self.folders

    def _legacy_folders(self) -> list[dict[str, Any]]:
        """
        Every folder from GET /api/folders, paged, nested folders listed through parentUid, in the App Platform shape.

        :return:
        """

        items: list[dict[str, Any]] = []
        pending: list[str | None] = [None]
        seen: set[str] = set()
        while pending:
            parent_uid = pending.pop(0)
            page = 1
            while True:
                params: dict[str, Any] = {"limit": self.LEGACY_PAGE_SIZE, "page": page}
                if parent_uid:
                    params["parentUid"] = parent_uid
                hits = self.get("folders", old_style=True, params=params) or []
                for hit in hits:
                    uid = hit.get("uid") if isinstance(hit, dict) else None
                    if not uid or uid in seen:
                        continue
                    seen.add(uid)
                    parent = hit.get("parentUid") or parent_uid
                    items.append({"kind": Folder.KIND, "metadata": {"name": uid, "annotations": {Folder.PARENT_ANNOTATION_KEY: parent} if parent else {}},
                                  "spec": {"title": hit.get("title")}})
                    pending.append(uid)
                if len(hits) < self.LEGACY_PAGE_SIZE:
                    break
                page += 1
        return items

    def _folders_path(self, name: str | None = None) -> str:
        """
        Relative folders path, or the folder's path. The name goes into the path, so it is validated.

        :param name: folder uid (metadata.name)
        :return:
        """

        if name is not None:
            GrafanaObject.validate_uid(name, "folder uid")
        return f"{Folder.API_VERSION}/namespaces/{self.namespace}/folders" + (f"/{name}" if name else "")

    def _alert_rules_path(self, name: str | None = None) -> str:
        """
        Relative alert rules path, or the rule's path. The name goes into the path, so it is validated.

        :param name: rule uid (metadata.name)
        :return:
        """

        if name is not None:
            GrafanaObject.validate_uid(name, "alert rule name")
        return f"{AlertRule.API_VERSION}/namespaces/{self.namespace}/alertrules" + (f"/{name}" if name else "")

    def init_alert_rules(self, folder_uid: str | None = None, group: str | None = None) -> list[AlertRule]:
        """
        Init alert rules, optionally of one folder and/or group. The server side labelSelector is checked again
        client side: a server ignoring the selector never widens the result.

        :param folder_uid:
        :param group:
        :return:
        """

        selectors = []
        for key, value, description in [(AlertRule.FOLDER_LABEL_KEY, folder_uid, "folder_uid"),
                                        (AlertRule.GROUP_LABEL_KEY, group, "group")]:
            if value is not None:
                AlertRule.validate_label_value(value, description)
                selectors.append(f"{key}={value}")
        params = {"labelSelector": ",".join(selectors)} if selectors else None
        items = self._call_with_retries("list alert rules",
                                        lambda: self.get_paginated_items(self._alert_rules_path(), params=params))
        self.alert_rules = [rule for rule in (AlertRule(dict_src) for dict_src in items)
                            if (folder_uid is None or rule.folder_uid == folder_uid) and (group is None or rule.group == group)]
        return self.alert_rules

    def get_alert_rule_raw(self, name: str) -> dict[str, Any] | None:
        """
        Alert rule by name (uid).

        :param name:
        :return: None if the rule does not exist.
        """

        path = self._alert_rules_path(name)
        try:
            return self._call_with_retries(f"get alert rule {name}", lambda: self.get(path))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 404:
                return None
            raise

    def create_alert_rule_raw(self, dict_request: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        """
        Create alert rule from raw dict.

        :param dict_request: AlertRule.generate_create_request()
        :param dry_run: the server validates the request but stores nothing.
        :return: the created rule
        """

        name, title = (dict_request.get("metadata") or {}).get("name"), (dict_request.get("spec") or {}).get("title")
        params = {"dryRun": "All"} if dry_run else None
        response = self._call_with_retries(f"create alert rule {name}",
                                           lambda: self.post(self._alert_rules_path(), dict_request, params=params))
        logger.info(f"{'Dry run: would create' if dry_run else 'Created'} alert rule '{name}' '{title}'")
        return response

    def update_alert_rule_raw(self, dict_request: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        """
        Replace alert rule from raw dict.

        :param dict_request: AlertRule.generate_update_request(), carries metadata.resourceVersion.
        :param dry_run: the server validates the request but stores nothing.
        :return: the updated rule
        """

        metadata = dict_request.get("metadata") or {}
        name = metadata.get("name")
        if not metadata.get("resourceVersion"):
            raise ValueError(f"Alert rule '{name}' update request must carry metadata.resourceVersion")
        path = self._alert_rules_path(name)
        params = {"dryRun": "All"} if dry_run else None
        response = self._call_with_retries(f"update alert rule {name}", lambda: self.put(path, dict_request, params=params))
        logger.info(f"{'Dry run: would update' if dry_run else 'Updated'} alert rule '{name}' "
                    f"'{(dict_request.get('spec') or {}).get('title')}'")
        return response

    def delete_alert_rule(self, name: str, dry_run: bool = False) -> bool:
        """
        Delete alert rule.

        :param name:
        :param dry_run: the server validates the request but deletes nothing.
        :return: False if the rule did not exist.
        """

        path = self._alert_rules_path(name)
        params = {"dryRun": "All"} if dry_run else None
        try:
            self._call_with_retries(f"delete alert rule {name}", lambda: self.delete(path, params=params))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            logger.info(f"Alert rule '{name}' does not exist, nothing to delete")
            return False
        logger.info(f"{'Dry run: would delete' if dry_run else 'Deleted'} alert rule '{name}'")
        return True

    def provision_alert_rule(self, desired: AlertRule, dry_run: bool = False) -> str:
        """
        Idempotent create or update of one alert rule by its name. A 409 Conflict (changed concurrently) is retried
        after re-reading the rule, ALERT_RULE_WRITE_ATTEMPTS attempts in total.

        :param desired: validated first. Updated from the server response, unless dry run.
        :param dry_run: the server validates the writes but stores nothing.
        :return: "created", "updated" or "unchanged"
        """

        desired.validate()
        attempt = 1
        while True:
            try:
                return self._provision_alert_rule_attempt(desired, dry_run)
            except GrafanaAPIError as error_inst:
                if error_inst.status_code != 409 or attempt >= self.ALERT_RULE_WRITE_ATTEMPTS:
                    raise
            attempt += 1
            logger.info(f"Alert rule '{desired.name}' changed concurrently (409 Conflict), re-reading it. "
                        f"Attempt {attempt}/{self.ALERT_RULE_WRITE_ATTEMPTS}")

    def _provision_alert_rule_attempt(self, desired: AlertRule, dry_run: bool) -> str:
        """
        Read the rule, create it if missing, update it if different.

        :param desired:
        :param dry_run:
        :return: "created", "updated" or "unchanged"
        """

        current_dict = self.get_alert_rule_raw(desired.name)
        if current_dict is None:
            response = self.create_alert_rule_raw(desired.generate_create_request(), dry_run=dry_run)
            if not dry_run:
                desired.update_from_raw_response(response)
            return "created"

        current = AlertRule(current_dict)
        differences = desired.get_differences(current)
        if not differences:
            logger.info(f"Alert rule '{desired.name}' is unchanged")
            desired.update_from_raw_response(current_dict)
            return "unchanged"

        if (current.folder_uid, current.group) != (desired.folder_uid, desired.group):
            logger.info(f"Moving rule {desired.name} from folder/group {current.folder_uid}/{current.group} to "
                        f"{desired.folder_uid}/{desired.group}")
        logger.info(f"Alert rule '{desired.name}' differs in: {', '.join(differences)}")
        response = self.update_alert_rule_raw(desired.generate_update_request(current), dry_run=dry_run)
        if not dry_run:
            desired.update_from_raw_response(response)
        return "updated"

    def provision_alert_rules(self, desired_rules: list[AlertRule], folder_uid: str, group: str,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                              delete_stale: bool = True, dry_run: bool = False) -> dict[str, list[str]]:
        """
        Reconcile all the rules of one folder and group: the group is the ownership boundary, only its rules are
        created, updated or deleted. The folder must exist (provision_folder), the contact points too.
        Then the group's evaluation interval is reconciled (provision_alert_rule_group_interval): the AlertRule API
        ignores spec.trigger.interval of grouped rules, a new group would stay at Grafana's 60s default.

        :param desired_rules: the complete set, the group index follows the list order. Folder and group are set here.
            Empty with delete_stale - delete the whole group, no interval write.
        :param folder_uid:
        :param group: the group's rules have the same trigger.interval, it becomes the group's interval.
        :param delete_stale: delete the group's rules missing in desired_rules.
        :param dry_run: the server validates the rule writes but stores nothing, the group interval is only read.
        :return: {"created": [names], "updated": [...], "unchanged": [...], "deleted": [...],
            "group_interval_updated": [group] when the group interval was (dry run: would be) changed, else []}
        """

        AlertRule.validate_label_value(folder_uid, "folder_uid", allow_empty=False)
        AlertRule.validate_label_value(group, "group", allow_empty=False)
        if not desired_rules and not delete_stale:
            raise ValueError("desired_rules is empty: pass delete_stale=True to delete the whole group")
        AlertRule.validate_group_rules(desired_rules)
        for index, rule in enumerate(desired_rules):
            rule.set_folder_uid(folder_uid)
            rule.set_group(group, index)
            rule.validate()
        # Read before the rule writes: they update the desired rules from the server copies, which carry the
        # group's current interval.
        desired_interval = desired_rules[0].spec["trigger"]["interval"] if desired_rules else None

        current_rules = self.init_alert_rules(folder_uid=folder_uid, group=group)
        self._check_alert_rules_ownership(desired_rules, current_rules, folder_uid, group)

        ret: dict[str, list[str]] = {"created": [], "updated": [], "unchanged": [], "deleted": []}
        for rule in desired_rules:
            ret[self.provision_alert_rule(rule, dry_run=dry_run)].append(rule.name)

        if delete_stale:
            desired_names = {rule.name for rule in desired_rules}
            stale_rules = [rule for rule in current_rules if rule.name not in desired_names]
            if not desired_rules:
                logger.warning(f"No desired alert rules for folder={folder_uid} group={group}: deleting all "
                               f"{len(stale_rules)} rules of the group")
            for rule in stale_rules:
                # Checked again just before the call: never delete a rule of another folder or group.
                if (rule.folder_uid, rule.group) != (folder_uid, group):
                    logger.warning(f"Not deleting alert rule '{rule.name}': it is in folder/group "
                                   f"{rule.folder_uid}/{rule.group}, not in {folder_uid}/{group}")
                elif self.delete_alert_rule(rule.name, dry_run=dry_run):
                    ret["deleted"].append(rule.name)

        # After the rule writes: a new group exists only now, created at the 60s default.
        ret["group_interval_updated"] = [group] if desired_interval is not None and self._provision_alert_rules_group_interval(
            desired_rules, folder_uid, group, desired_interval, dry_run) else []

        logger.info(f"Provisioned alert rules folder={folder_uid} group={group}: "
                    f"{' '.join(f'{key}={len(names)}' for key, names in ret.items())}")
        return ret

    def _provision_alert_rules_group_interval(self, desired_rules: list[AlertRule], folder_uid: str, group: str,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                              interval: str, dry_run: bool) -> bool:
        """
        provision_alert_rules' group interval step, after the rule writes.

        :param desired_rules: not empty. Their trigger.interval is set back to interval when the group has it.
        :param folder_uid:
        :param group:
        :param interval: the desired rules' trigger.interval, read before the rule writes.
        :param dry_run:
        :return: the group interval was (dry run: would be) changed.
        """

        result = self.provision_alert_rule_group_interval(folder_uid, group, interval, dry_run=dry_run)
        if result in ("updated", "unchanged"):
            # The rule writes copied the old group interval from the server into the rules: the group has the
            # desired one now, and the rules stay usable as the desired set of a next call.
            for rule in desired_rules:
                rule.spec["trigger"]["interval"] = interval
        elif result == "missing":
            if not dry_run:
                raise RuntimeError(f"Alert rule group {folder_uid}/{group} is missing after provisioning "
                                   f"{len(desired_rules)} rules: its interval was not set")
            logger.info(f"Dry run: alert rule group {folder_uid}/{group} is new, its interval would be set after "
                        f"the rules are created")
        return result in ("updated", "dry_run")

    def _alert_rule_group_path(self, folder_uid: str, group: str) -> str:
        """
        Relative provisioning API path of a rule group (old style, /api/). Folder and group go into the path, so they
        are validated.

        :param folder_uid:
        :param group:
        :return:
        """

        AlertRule.validate_label_value(folder_uid, "folder_uid", allow_empty=False)
        AlertRule.validate_label_value(group, "group", allow_empty=False)
        return f"v1/provisioning/folder/{folder_uid}/rule-groups/{group}"

    def get_alert_rule_group_raw(self, folder_uid: str, group: str) -> dict[str, Any] | None:
        """
        Rule group from the provisioning API: {"title", "folderUid", "interval" (int seconds), "rules": [...]}.

        :param folder_uid:
        :param group:
        :return: None if the group does not exist (has no rules).
        """

        path = self._alert_rule_group_path(folder_uid, group)
        try:
            return self._call_with_retries(f"get alert rule group {folder_uid}/{group}",
                                           lambda: self.get(path, old_style=True))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 404:
                return None
            raise

    def provision_alert_rule_group_interval(self, folder_uid: str, group: str, interval: str,
                                            dry_run: bool = False) -> str:
        """
        Set the evaluation interval of an existing rule group, only when it differs. In Grafana the interval belongs to
        the group: the AlertRule API ignores spec.trigger.interval of grouped rules, only the rule-group endpoint
        changes it.
        The PUT replaces the whole group (a rule left out is deleted), so the GET body is sent back with only "interval"
        changed, with X-Disable-Provenance (else the rules become read-only "api" provisioned in the UI). The group is
        read again after the PUT: same rule uids in the same order and the new interval, else RuntimeError.

        :param folder_uid:
        :param group:
        :param interval: Prometheus duration, e.g. "5m": more than 0, a multiple of BASE_EVALUATION_INTERVAL_SECONDS.
        :param dry_run: read and log only. The rule-group endpoints have no server side dry run.
        :return: "missing" (no such group), "unchanged", "dry_run" (would update) or "updated"
        """

        path = self._alert_rule_group_path(folder_uid, group)
        milliseconds = AlertRule.parse_duration(interval)
        base_milliseconds = AlertRule.BASE_EVALUATION_INTERVAL_SECONDS * 1000
        if milliseconds <= 0 or milliseconds % base_milliseconds:
            raise ValueError(f"Invalid alert rule group interval {interval!r}: expected more than 0 and a multiple of "
                             f"{AlertRule.BASE_EVALUATION_INTERVAL_SECONDS}s")
        desired_seconds = milliseconds // 1000

        current = self.get_alert_rule_group_raw(folder_uid, group)
        if current is None:
            logger.info(f"Alert rule group {folder_uid}/{group} does not exist, no interval to set")
            return "missing"
        if current.get("interval") == desired_seconds:
            logger.info(f"Alert rule group {folder_uid}/{group} interval is unchanged: {desired_seconds}s")
            return "unchanged"

        logger.info(f"{'Dry run: ' if dry_run else ''}Alert rule group {folder_uid}/{group} interval "
                    f"{current.get('interval')}s -> {desired_seconds}s")
        if dry_run:
            return "dry_run"

        request = copy.deepcopy(current)
        request["interval"] = desired_seconds
        self._call_with_retries(f"update alert rule group {folder_uid}/{group}",
                                lambda: self.put(path, request, old_style=True, headers={"X-Disable-Provenance": "true"}))

        updated = self.get_alert_rule_group_raw(folder_uid, group)
        uids = [rule.get("uid") for rule in current.get("rules") or []]
        updated_uids = None if updated is None else [rule.get("uid") for rule in updated.get("rules") or []]
        if updated is None or updated.get("interval") != desired_seconds or updated_uids != uids:
            got = "no group" if updated is None else f"interval {updated.get('interval')}s and rules {updated_uids}"
            raise RuntimeError(f"Alert rule group {folder_uid}/{group} check after the interval update failed: "
                               f"expected interval {desired_seconds}s and rules {uids}, got {got}")
        logger.info(f"Updated alert rule group {folder_uid}/{group} interval to {desired_seconds}s")
        return "updated"

    def _check_alert_rules_ownership(self, desired_rules: list[AlertRule], current_rules: list[AlertRule],
                                     folder_uid: str, group: str) -> None:
        """
        Never take over a rule of another folder or group, ungrouped included: raise before any write.

        :param desired_rules:
        :param current_rules: the folder's group's rules
        :param folder_uid:
        :param group:
        :return:
        """

        owned_names = {rule.name for rule in current_rules}
        for rule in desired_rules:
            current_dict = None if rule.name in owned_names else self.get_alert_rule_raw(rule.name)
            current = AlertRule(current_dict) if current_dict is not None else None
            if current is not None and (current.folder_uid, current.group) != (folder_uid, group):
                raise RuntimeError(f"Alert rule '{rule.name}' exists in folder '{current.folder_uid}' group "
                                   f"'{current.group}', not in folder '{folder_uid}' group '{group}': not taking it over")

    def provision_folder(self, title: str, uid: str | None = None, parent_uid: str | None = None,
                         description: str | None = None) -> str:
        """
        Find the folder by title and parent, create it if missing. Existing folders are never renamed or moved.

        :param title:
        :param uid: uid for a new folder. Default: generated from the title.
        :param parent_uid: None - top level folder.
        :param description: for a new folder.
        :return: folder uid
        """

        matches = [folder for folder in self._call_with_retries("list folders", self.init_folders)
                   if folder.title == title and folder.parent_uid == (parent_uid or None)]
        if len(matches) > 1:
            raise RuntimeError(f"Found {len(matches)} folders titled '{title}' in parent '{parent_uid}': "
                               f"{[folder.metadata['name'] for folder in matches]}")
        if matches:
            if uid is not None and uid != matches[0].metadata["name"]:
                logger.warning(f"Folder '{title}' exists with uid '{matches[0].metadata['name']}', not '{uid}'")
            return matches[0].metadata["name"]

        uid = uid or GrafanaObject.generate_uid(title)
        path = self._folders_path(uid)
        try:
            existing = Folder(self._call_with_retries(f"get folder {uid}", lambda: self.get(path)))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
        else:
            if existing.title != title or existing.parent_uid != (parent_uid or None):
                raise RuntimeError(f"Folder uid '{uid}' is used by folder '{existing.title}' in parent "
                                   f"'{existing.parent_uid}', can not create folder '{title}' in parent '{parent_uid}'")
            return uid

        request = Folder.new(title, uid, parent_uid=parent_uid, description=description).generate_create_request()
        self._call_with_retries(f"create folder {uid}", lambda: self.post(self._folders_path(), request))
        logger.info(f"Created folder '{title}' uid '{uid}'")
        return uid

    # Contact points: notifications.alerting.grafana.app/v1beta1 receivers. The server ignores dryRun for receivers
    # (it writes), so these methods never send it: their dry_run is client side only.

    def _receivers_path(self, name: str | None = None) -> str:
        """
        Relative contact points (receivers) path, or the contact point's path. The name goes into the path, so it is
        validated: any uid the server may return (Receiver.PATH_UID_REGEX), but not the "." and ".." path segments,
        which would address another resource.

        :param name: receiver uid (metadata.name)
        :return:
        """

        if name is not None and (not isinstance(name, str) or Receiver.PATH_UID_REGEX.fullmatch(name) is None or
                                 name in (".", "..")):
            raise ValueError(f"Invalid contact point uid {name!r}: expected 1 to 253 characters matching "
                             f"{Receiver.PATH_UID_REGEX.pattern}, not '.' or '..'")
        return f"{Receiver.API_VERSION}/namespaces/{self.namespace}/receivers" + (f"/{name}" if name else "")

    @staticmethod
    def escape_field_selector_value(value: str) -> str:
        r"""
        Kubernetes field selector value: "\" becomes "\\", "," becomes "\," and "=" becomes "\=".

        :param value:
        :return:
        """

        return value.replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=")

    def init_receivers(self, title: str | None = None) -> list[Receiver]:
        """
        Init contact points, all the pages. The list includes Grafana's own default contact point.

        :param title: only the contact point with this exact title. Sent as a spec.title fieldSelector and checked
            again client side: a server ignoring the selector never widens the result.
        :return:
        """

        params = None if title is None else {"fieldSelector": f"spec.title={self.escape_field_selector_value(title)}"}
        items = self._call_with_retries("list contact points",
                                        lambda: self.get_paginated_items(self._receivers_path(), params=params))
        self.receivers = [receiver for receiver in (Receiver(dict_src) for dict_src in items)
                          if title is None or receiver.title == title]
        return self.receivers

    def find_receiver_by_title(self, title: str) -> Receiver | None:
        """
        The contact point with the exact title. Titles are unique in Grafana: more than one raises.

        :param title:
        :return: None if there is none.
        """

        matches = self.init_receivers(title)
        if len(matches) > 1:
            raise RuntimeError(f"Found {len(matches)} contact points titled '{title}': "
                               f"{[receiver.name for receiver in matches]}, titles must be unique in Grafana")
        return matches[0] if matches else None

    def get_receiver_raw(self, name: str) -> dict[str, Any] | None:
        """
        Contact point by uid.

        :param name: receiver uid (metadata.name)
        :return: None if the contact point does not exist.
        """

        path = self._receivers_path(name)
        try:
            return self._call_with_retries(f"get contact point {name}", lambda: self.get(path))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 404:
                return None
            raise

    def create_receiver_raw(self, dict_request: dict[str, Any]) -> dict[str, Any]:
        """
        Create contact point from raw dict.

        :param dict_request: Receiver.generate_create_request()
        :return: the created contact point
        """

        title = (dict_request.get("spec") or {}).get("title")
        response = self._call_with_retries(f"create contact point '{title}'",
                                           lambda: self.post(self._receivers_path(), dict_request))
        logger.info(f"Created contact point '{title}' uid '{(response.get('metadata') or {}).get('name')}'")
        return response

    def update_receiver_raw(self, dict_request: dict[str, Any]) -> dict[str, Any]:
        """
        Replace contact point from raw dict.

        :param dict_request: Receiver.generate_update_request(), carries metadata.name and metadata.resourceVersion.
        :return: the updated contact point
        """

        metadata = dict_request.get("metadata") or {}
        title = (dict_request.get("spec") or {}).get("title")
        if not metadata.get("name") or not metadata.get("resourceVersion"):
            raise ValueError(f"Contact point '{title}' update request must carry metadata.name and metadata.resourceVersion")
        path = self._receivers_path(metadata["name"])
        response = self._call_with_retries(f"update contact point '{title}'", lambda: self.put(path, dict_request))
        logger.info(f"Updated contact point '{title}'")
        return response

    def delete_receiver(self, name: str, dry_run: bool = False) -> bool:
        """
        Delete contact point. One used by notification policies or alert rules can not be deleted: GrafanaAPIError
        409, its message says what uses it.

        :param name: receiver uid (metadata.name)
        :param dry_run: client side only (the server ignores dryRun for receivers): log it, send no request.
        :return: False if the contact point did not exist.
        """

        path = self._receivers_path(name)
        if dry_run:
            logger.info(f"Dry run: would delete contact point '{name}'")
            return True
        try:
            self._call_with_retries(f"delete contact point {name}", lambda: self.delete(path))
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            logger.info(f"Contact point '{name}' does not exist, nothing to delete")
            return False
        logger.info(f"Deleted contact point '{name}'")
        return True

    def provision_receiver(self, desired: Receiver, dry_run: bool = False) -> str:
        """
        Idempotent create or update of one contact point, identified by its title: alert rules and notification
        policies reference contact points by title. Never deletes, never renames, never takes over another contact
        point's uid and never changes a contact point owned by file provisioning or an import. A 409 Conflict
        (created or changed concurrently) is retried after re-reading the contact point,
        ALERT_RULE_WRITE_ATTEMPTS attempts in total.

        :param desired: e.g. Receiver.new(title, [GrafanaAPI.build_sns_integration(...)]). Validated first.
            Updated from the server copy, unless dry run.
        :param dry_run: client side only (the server ignores dryRun for receivers): compare and log, send no write
            request.
        :return: "created", "updated" or "unchanged"
        """

        desired.validate()
        attempt = 1
        while True:
            try:
                return self._provision_receiver_attempt(desired, dry_run)
            except GrafanaAPIError as error_inst:
                if error_inst.status_code != 409 or attempt >= self.ALERT_RULE_WRITE_ATTEMPTS:
                    raise
            attempt += 1
            logger.info(f"Contact point '{desired.title}' was created or changed concurrently (409 Conflict), re-reading "
                        f"it. Attempt {attempt}/{self.ALERT_RULE_WRITE_ATTEMPTS}")

    def _provision_receiver_attempt(self, desired: Receiver, dry_run: bool) -> str:
        """
        Find the contact point by title, create it if missing, update it if different.

        :param desired:
        :param dry_run:
        :return: "created", "updated" or "unchanged"
        """

        # desired.validate() checked the title: a non-empty string.
        current = self.find_receiver_by_title(desired.title or "")
        if current is None:
            return self._create_receiver(desired, dry_run)
        return self._update_receiver(desired, current, dry_run)

    def _create_receiver(self, desired: Receiver, dry_run: bool) -> str:
        """
        Create the contact point: no contact point has its title. Its uid, when set, must not be used.

        :param desired:
        :param dry_run:
        :return: "created"
        """

        if desired.name is not None:
            existing = self.get_receiver_raw(desired.name)
            if existing is not None:
                raise RuntimeError(f"Contact point uid '{desired.name}' is used by contact point "
                                   f"'{Receiver(existing).title}': not creating contact point '{desired.title}' with it")
        if dry_run:
            logger.info(f"Dry run: would create contact point '{desired.title}'")
            return "created"
        desired.update_from_raw_response(self.create_receiver_raw(desired.generate_create_request()))
        return "created"

    def _update_receiver(self, desired: Receiver, current: Receiver, dry_run: bool) -> str:
        """
        Update the contact point with the desired title if it differs. Only paths are logged, never setting values.

        :param desired:
        :param current: the server copy with the desired title
        :param dry_run:
        :return: "updated" or "unchanged"
        """

        if current.provenance in Receiver.UNMANAGEABLE_PROVENANCES:
            raise RuntimeError(f"Contact point '{desired.title}' has provenance '{current.provenance}': it is managed by "
                               f"file provisioning or an imported configuration, not changing it")
        if desired.name is not None and desired.name != current.name:
            logger.warning(f"Contact point '{desired.title}' exists with uid '{current.name}', not '{desired.name}': "
                           f"keeping the existing uid, contact points are identified by title")
        differences = desired.get_differences(current)
        if not differences:
            logger.info(f"Contact point '{desired.title}' is unchanged")
            desired.update_from_raw_response(current.dict_src)
            return "unchanged"

        logger.info(f"Contact point '{desired.title}' differs in: {', '.join(differences)}")
        removed_types = desired.get_removed_integration_types(current)
        if removed_types:
            logger.info(f"Contact point '{desired.title}' update removes integrations of types: {', '.join(removed_types)}")
        if dry_run:
            logger.info(f"Dry run: would update contact point '{desired.title}'")
            return "updated"
        desired.update_from_raw_response(self.update_receiver_raw(desired.generate_update_request(current)))
        return "updated"

    def test_receiver_integration(self, receiver_name: str | None, integration: dict[str, Any],
                                  alert_labels: dict[str, str] | None = None,
                                  alert_annotations: dict[str, str] | None = None) -> dict[str, Any]:
        """
        Test a contact point integration. THE CALL SENDS A REAL NOTIFICATION (e.g. publishes to the SNS topic).
        Never retried: a retry could send a duplicate notification.

        :param receiver_name: uid of the saved contact point the integration belongs to. To reuse its stored secrets,
            pass the integration's uid and secureFields {path: True}. None - test an integration that is not saved:
            then without uid and secureFields.
        :param integration: type, settings, optional uid, version (default "v1"), disableResolveMessage, secureFields.
        :param alert_labels: labels of the test alert.
        :param alert_annotations: annotations of the test alert.
        :return: {"status": "success" or "failure", "duration": ..., "error": ...}: a failed delivery is returned, not
            raised. HTTP errors raise GrafanaAPIError.
        """

        request_integration = self._test_request_integration(receiver_name, integration)
        path = self._receivers_path(Receiver.NEW_RECEIVER_TEST_UID if receiver_name is None else receiver_name) + "/test"
        response = self.post(path, {"integration": request_integration,
                                    "alert": {"labels": alert_labels or {}, "annotations": alert_annotations or {}}})
        logger.info(f"Tested {request_integration['type']} integration of contact point "
                    f"'{Receiver.NEW_RECEIVER_TEST_UID if receiver_name is None else receiver_name}': "
                    f"status '{response.get('status')}', duration '{response.get('duration')}'")
        return response

    @staticmethod
    def _test_request_integration(receiver_name: str | None, integration: dict[str, Any]) -> dict[str, Any]:
        """
        The integration of a test request, checked as the server checks it.

        :param receiver_name: None - an integration that is not saved.
        :param integration:
        :return:
        """

        if not isinstance(integration, dict) or not isinstance(integration.get("type"), str) or not integration["type"] \
                or not isinstance(integration.get("settings"), dict):
            raise ValueError("The tested contact point integration needs a type and a settings dict")
        uid, secure_fields = integration.get("uid"), integration.get("secureFields")
        if receiver_name is None and (uid or secure_fields):
            raise ValueError("An integration that is not saved is tested without uid and secureFields: stored secrets "
                             "belong to a saved contact point, pass its receiver_name")
        if secure_fields and not uid:
            raise ValueError("secureFields reuse the stored secrets of a saved integration: pass its uid too")
        ret: dict[str, Any] = {"type": integration["type"],
                               "version": integration.get("version") or Receiver.DEFAULT_INTEGRATION_VERSION,
                               "settings": copy.deepcopy(integration["settings"])}
        if uid:
            ret["uid"] = uid
        if integration.get("disableResolveMessage") is not None:
            ret["disableResolveMessage"] = integration["disableResolveMessage"]
        if secure_fields:
            ret["secureFields"] = copy.deepcopy(secure_fields)
        return ret

    def test_receiver(self, title: str, alert_labels: dict[str, str] | None = None,
                      alert_annotations: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """
        Test every integration of a saved contact point with its stored settings and secrets.
        EACH INTEGRATION SENDS A REAL NOTIFICATION (e.g. publishes to the SNS topic).

        :param title:
        :param alert_labels: labels of the test alert.
        :param alert_annotations: annotations of the test alert.
        :return: the test_receiver_integration results in integration order.
        """

        current = self.find_receiver_by_title(title)
        if current is None:
            raise ValueError(f"Contact point not found: {title}")
        return [self.test_receiver_integration(current.name, {"uid": integration.get("uid"),
                                                              "type": integration.get("type"),
                                                              "version": integration.get("version"),
                                                              "disableResolveMessage": integration.get("disableResolveMessage"),
                                                              "settings": integration.get("settings"),
                                                              "secureFields": integration.get("secureFields")},
                                               alert_labels=alert_labels, alert_annotations=alert_annotations)
                for integration in current.integrations]

    # Debugging: server and data source health, alert state history, Alertmanager alerts and silences, contact points and
    # notification policies (App Platform with a provisioning API fallback for Grafana 12), rule evaluation, annotations,
    # dashboard search and template variable options. Read only: GET, or POST to /api/ds/query and /api/v1/eval.

    def get_server_health(self) -> dict[str, Any]:
        """
        Grafana's health: GET /api/health, no permission needed.

        :return: {"version", "commit", "database": "ok", ...}
        """

        return self.get("health", old_style=True)

    def check_datasource_health(self, uid: str) -> dict[str, Any]:
        """
        Run a data source's health check: GET /api/datasources/uid/{uid}/health. Grafana answers 200 when the status is
        OK and 400 with the same payload otherwise.

        :param uid: data source uid
        :return: {"status": "OK", "ERROR" or another plugin status, "message", "details": optional}, or
            {"status": "NOT_SUPPORTED", "message"} when the plugin has no health check (404 or "not implemented").
        """

        GrafanaObject.validate_uid(uid, "data source uid")
        try:
            return self.get(f"datasources/uid/{uid}/health", old_style=True)
        except GrafanaAPIError as error_inst:
            payload = self.error_payload(error_inst)
            if error_inst.status_code == 400 and isinstance(payload.get("status"), str):
                return payload
            if error_inst.status_code in (404, 501) or "not implemented" in error_inst.response_text.lower():
                return {"status": "NOT_SUPPORTED", "message": "The data source plugin has no health check"}
            if "Unable to load datasource metadata" in error_inst.response_text:
                raise ValueError(f"Data source not found: {uid}, get the uids with list_datasources") from error_inst
            raise

    def get_alert_state_history(self, rule_uid: str | None = None, time_from: str | int = "now-24h",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                                time_to: str | int = "now", labels: dict[str, str] | None = None,
                                current_state: str | None = None, previous_state: str | None = None,
                                limit: int | None = None) -> dict[str, Any]:
        """
        Alert state transitions: GET /api/v1/rules/history (from and to in Unix seconds, ruleUID, current, previous,
        limit, instance labels as labels_<name>). The frame depends on the history backend: "annotations" returns the
        fields time, text, prev, next, data and needs ruleUID; "loki" returns time, line (one JSON entry per transition)
        and labels.

        :param rule_uid: required by the annotations backend.
        :param time_from: see time_utils
        :param time_to:
        :param labels: instance labels to match exactly
        :param current_state: e.g. "Alerting", "Normal"
        :param previous_state:
        :param limit:
        :return: the data frame
        """

        time_range = check_time_range(time_from, time_to)
        params: dict[str, Any] = {"from": int(time_range[0].timestamp()), "to": int(time_range[1].timestamp())}
        if rule_uid:
            GrafanaObject.validate_uid(rule_uid, "rule uid")
            params["ruleUID"] = rule_uid
        for key, value in [("current", current_state), ("previous", previous_state), ("limit", limit)]:
            if value:
                params[key] = value
        for key, value in (labels or {}).items():
            params[f"labels_{key}"] = str(value)
        try:
            return self.get("v1/rules/history", old_style=True, params=params)
        except GrafanaAPIError as error_inst:
            message = self.error_message(error_inst)
            if "ruleUID is required" in error_inst.response_text:
                raise ValueError("This Grafana keeps the alert state history in annotations, which need a rule: pass rule_uid "
                                 "(get the uids with list_alert_rules or list_alert_states)") from error_inst
            if error_inst.status_code == 400:
                raise ValueError(f"Invalid state history query: {message}") from error_inst
            if error_inst.status_code == 404:
                raise ValueError("This Grafana has no alert state history API (/api/v1/rules/history)") from error_inst
            if error_inst.status_code >= 500:
                raise RuntimeError(f"The alert state history backend failed or is unavailable: {message}. Check "
                                   f"[unified_alerting.state_history] in the Grafana configuration") from error_inst
            raise

    def get_alertmanager_alerts(self, filters: list[str] | None = None, receiver: str | None = None) -> list[dict[str, Any]]:
        """
        The alerts of Grafana's Alertmanager, active, silenced and inhibited: GET /api/alertmanager/grafana/api/v2/alerts.

        :param filters: label matchers, sent as repeated "filter", e.g. ['alertname="Rule Horey"', 'team=~"horey.*"']
        :param receiver: contact point name regex
        :return: Alertmanager v2 alerts: labels, annotations, status {state, silencedBy, inhibitedBy}, receivers,
            startsAt, updatedAt, endsAt
        """

        params: dict[str, Any] = {}
        if filters:
            params["filter"] = list(filters)
        if receiver:
            params["receiver"] = receiver
        try:
            return self.get("alertmanager/grafana/api/v2/alerts", old_style=True, params=params or None)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 400:
                raise ValueError(f"Invalid alert filter: {self.error_message(error_inst)}. A matcher looks like "
                                 f"alertname=\"Rule Horey\" or team=~\"horey.*\"") from error_inst
            raise

    def get_silences(self, filters: list[str] | None = None, rule_metadata: bool = True) -> list[dict[str, Any]]:
        """
        The silences of Grafana's Alertmanager: GET /api/alertmanager/grafana/api/v2/silences.

        :param filters: label matchers, sent as repeated "filter"
        :param rule_metadata: ruleMetadata=true: each silence of a rule gets metadata {rule_uid, rule_title, folder_uid}
        :return: Alertmanager v2 silences: id, status {state}, matchers, startsAt, endsAt, createdBy, comment, metadata
        """

        params: dict[str, Any] = {"ruleMetadata": "true" if rule_metadata else "false"}
        if filters:
            params["filter"] = list(filters)
        try:
            return self.get("alertmanager/grafana/api/v2/silences", old_style=True, params=params)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 400:
                raise ValueError(f"Invalid silence filter: {self.error_message(error_inst)}. A matcher looks like "
                                 f"alertname=\"Rule Horey\" or team=~\"horey.*\"") from error_inst
            raise

    def get_contact_points(self, title: str | None = None) -> list[Receiver]:
        """
        Contact points from the receivers of notifications.alerting.grafana.app/v1beta1, or, where that API is not
        served (404, e.g. Grafana 12 serves only v0alpha1), from GET /api/v1/provisioning/contact-points: one entry per
        integration there, grouped by name into Receiver objects without uid, the secure settings ("[REDACTED]") listed
        in secureFields.

        :param title: only the contact point with this exact title
        :return:
        """

        try:
            return self.init_receivers(title)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
        grouped: dict[str, list[dict[str, Any]]] = {}
        provenances: dict[str, str] = {}
        for entry in self.get("v1/provisioning/contact-points", old_style=True, params={"name": title} if title else None) or []:
            if not isinstance(entry, dict) or (title is not None and entry.get("name") != title):
                continue
            settings = entry.get("settings") if isinstance(entry.get("settings"), dict) else {}
            grouped.setdefault(str(entry.get("name")), []).append({
                "uid": entry.get("uid"), "type": entry.get("type"), "disableResolveMessage": bool(entry.get("disableResolveMessage")),
                "settings": settings,
                "secureFields": {path: True for path, value in Receiver.flatten_settings(settings).items()
                                 if value == self.PROVISIONING_SECRET_VALUE}})
            provenances.setdefault(str(entry.get("name")), entry.get("provenance") or "")
        return [Receiver({"apiVersion": Receiver.API_VERSION, "kind": Receiver.KIND,
                          "metadata": {"annotations": {Receiver.PROVENANCE_ANNOTATION_KEY: provenances[name]}} if provenances[name] else {},
                          "spec": {"title": name, "integrations": integrations}})
                for name, integrations in grouped.items()]

    def get_routing_trees(self) -> tuple[str, dict[str, dict[str, Any]]]:
        """
        Every notification policy tree, normalized (NotificationPolicyTree): the RoutingTree resources of
        notifications.alerting.grafana.app/v1beta1, the default one named "user-defined"; where that API is not served,
        GET /api/v1/provisioning/policies, the default tree only.

        :return: ("routingtrees" or "provisioning", {name: root route}), the default tree first
        """

        try:
            items = self.get_paginated_items(f"{Receiver.API_VERSION}/namespaces/{self.namespace}/routingtrees")
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            items = None
        if items:
            trees = {str((item.get("metadata") or {}).get("name")): NotificationPolicyTree.from_routing_tree(item.get("spec") or {})
                     for item in items}
            default = self.ROUTING_TREE_NAME if self.ROUTING_TREE_NAME in trees else next(iter(trees))
            return "routingtrees", {default: trees.pop(default), **trees}
        return "provisioning", {self.ROUTING_TREE_NAME: NotificationPolicyTree.from_provisioning_route(
            self.get("v1/provisioning/policies", old_style=True))}

    def get_notification_policy_tree(self, name: str | None = None) -> dict[str, Any]:
        """
        A notification policy tree, normalized (NotificationPolicyTree), see get_routing_trees.

        :param name: a named routing tree; None, "user-defined" or "default" - the default tree
        :return: {"source": "routingtrees" or "provisioning", "name", "tree": the root route, "default_tree": the default
            tree's root route, "other_trees": [names of the other routing trees]}
        """

        source, trees = self.get_routing_trees()
        default = next(iter(trees))
        if name in (None, "", self.ROUTING_TREE_NAME, self.ROUTING_TREE_NAME_ALIAS):
            name = default
        if name not in trees:
            raise ValueError(f"Routing tree {name!r} not found, the routing trees: {list(trees)}")
        return {"source": source, "name": name, "tree": trees[name], "default_tree": trees[default],
                "other_trees": [tree_name for tree_name in trees if tree_name != name]}

    def get_rule_routing_context(self, uid: str) -> dict[str, Any]:
        """
        What routing a rule's alerts depends on: from rules.alerting.grafana.app/v1beta1, or GET
        /api/v1/provisioning/alert-rules/{uid} where that API is not served. The folder title comes from the folder:
        Grafana sets it as the grafana_folder label (pkg/services/ngalert/models/alert_rule.go FolderTitleLabel).

        :param uid: rule uid
        :return: {"uid", "title", "labels", "folder_uid", "folder_title" (None when the folder can not be read),
            "notification_settings": {"type", "receiver", "routing_tree", "group_by", "group_wait", "group_interval",
            "repeat_interval", "mute_time_intervals", "active_time_intervals"} or None}
        """

        dict_src = self.get_alert_rule_raw(uid)
        if dict_src is not None:
            rule = AlertRule(dict_src)
            spec = rule.spec or {}
            settings = spec.get("notificationSettings") if isinstance(spec.get("notificationSettings"), dict) else None
            title, labels, folder_uid = rule.title, spec.get("labels") or {}, rule.folder_uid
        else:
            try:
                provisioned = self.get(f"v1/provisioning/alert-rules/{uid}", old_style=True)
            except GrafanaAPIError as error_inst:
                if error_inst.status_code == 404:
                    raise ValueError(f"Alert rule not found: {uid}, get the uids with list_alert_rules") from error_inst
                raise
            settings = provisioned.get("notification_settings") if isinstance(provisioned.get("notification_settings"), dict) else None
            title, labels, folder_uid = provisioned.get("title"), provisioned.get("labels") or {}, provisioned.get("folderUID")
        folder_title = None
        if folder_uid:
            try:
                folder_title = Folder(self.get(self._folders_path(folder_uid))).title
            except (GrafanaAPIError, ValueError):
                folder_title = None
        return {"uid": uid, "title": title, "labels": {str(key): str(value) for key, value in labels.items()},
                "folder_uid": folder_uid, "folder_title": folder_title,
                "notification_settings": self.normalize_notification_settings(settings)}

    @staticmethod
    def normalize_notification_settings(settings: dict[str, Any] | None) -> dict[str, Any] | None:
        """
        A rule's notification settings from either API (camelCase of the App Platform, snake_case of provisioning).
        The type defaults to SimplifiedRouting, NamedRoutingTree when only a routing tree is set.

        :param settings:
        :return: {"type", "receiver", "routing_tree", "group_by", "group_wait", "group_interval", "repeat_interval",
            "mute_time_intervals", "active_time_intervals"}, None when the rule has none
        """

        if not settings:
            return None

        def field(camel: str, snake: str) -> Any:
            return settings.get(camel) if settings.get(camel) is not None else settings.get(snake)

        routing_tree = field("routingTree", "routing_tree") or settings.get("policy")
        settings_type = settings.get("type") or ("NamedRoutingTree" if routing_tree and not settings.get("receiver") else "SimplifiedRouting")
        return {"type": settings_type, "receiver": settings.get("receiver"), "routing_tree": routing_tree,
                "group_by": field("groupBy", "group_by"), "group_wait": field("groupWait", "group_wait"),
                "group_interval": field("groupInterval", "group_interval"), "repeat_interval": field("repeatInterval", "repeat_interval"),
                "mute_time_intervals": field("muteTimeIntervals", "mute_time_intervals") or [],
                "active_time_intervals": field("activeTimeIntervals", "active_time_intervals") or []}

    def get_notification_routing(self, labels: dict[str, str] | None = None, rule_uid: str | None = None,
                                 tree_name: str | None = None) -> dict[str, Any]:
        """
        How alerts are routed, as Grafana's Alertmanager routes them. Grafana puts generated routes before the user
        defined ones: first the autogenerated routes of the rules that set their contact point (SimplifiedRouting,
        matched by the labels __grafana_autogenerated__ and __grafana_receiver__, pkg/services/ngalert/notifier/
        autogen_alertmanager.go), then the named routing trees (NamedRoutingTree, matched by __grafana_managed_route__,
        pkg/services/ngalert/notifier/managed_routes.go), then the default tree.

        :param labels: alert labels; with rule_uid: instance labels laid over the rule's labels
        :param rule_uid: route this rule's alerts: by its notification settings
        :param tree_name: the tree to show and match, see get_notification_policy_tree; with rule_uid the rule decides
        :return: {"source", "name", "tree", "other_trees", "routing": "simplified", "named_tree" or
            "notification_policies", "matched_routes" (when labels or rule_uid), "labels_used" (rule_uid), "notes",
            "rule" (rule_uid: uid, title, notification_settings)}
        """

        notes: list[str] = []
        labels = {str(key): str(value) for key, value in (labels or {}).items()}
        settings = None
        ret: dict[str, Any] = {}
        if rule_uid:
            GrafanaObject.validate_uid(rule_uid, "rule uid")
            context = self.get_rule_routing_context(rule_uid)
            settings = context["notification_settings"]
            labels = {**context["labels"], "alertname": str(context["title"]),
                      **({"grafana_folder": context["folder_title"]} if context["folder_title"] else {}), **labels}
            if not context["folder_title"]:
                notes.append(f"The folder {context['folder_uid']!r} of the rule could not be read: grafana_folder is not in labels_used")
            ret.update({"rule": {"uid": rule_uid, "title": context["title"], "notification_settings": settings},
                        "labels_used": labels})
            if settings and settings["type"] == "NamedRoutingTree":
                tree_name = settings["routing_tree"]
            elif settings:
                tree_name = None
        elif labels.get(NotificationPolicyTree.RECEIVER_LABEL):
            settings = {"type": "SimplifiedRouting", "receiver": labels[NotificationPolicyTree.RECEIVER_LABEL]}
            if labels.get(NotificationPolicyTree.SETTINGS_HASH_LABEL):
                notes.append("The alert carries __grafana_route_settings_hash__: the rule overrides some of the grouping or "
                             "timing settings, pass rule_uid to see them")
        elif labels.get(NotificationPolicyTree.NAMED_ROUTE_LABEL):
            tree_name = labels[NotificationPolicyTree.NAMED_ROUTE_LABEL]
        policies = self.get_notification_policy_tree(tree_name)
        ret.update({key: policies[key] for key in ("source", "name", "tree", "other_trees")})
        if settings and settings["type"] == "SimplifiedRouting":
            ret["routing"] = "simplified"
            ret["matched_routes"] = [NotificationPolicyTree.simplified_route(settings, policies["default_tree"])]
            notes.append(f"The contact point {settings['receiver']!r} is set on the rule (simplified routing): the notification "
                         f"policy tree is not used for this rule's alerts")
        else:
            is_default = policies["tree"] is policies["default_tree"]
            ret["routing"] = "notification_policies" if is_default else "named_tree"
            if rule_uid or labels:
                # A named tree is a child of the default root: its unset receiver and group_by come from there, its unset
                # timings are Alertmanager's defaults (managed_routes.go GeneratedSubRoute).
                ret["matched_routes"] = NotificationPolicyTree.match(
                    policies["tree"], labels, None if is_default else NotificationPolicyTree.inherited_from(policies["default_tree"]),
                    "(default policy)" if is_default else f"(routing tree {policies['name']})")
        if not rule_uid and ret["routing"] == "notification_policies":
            simplified_rules = self.count_simplified_routing_rules()
            if simplified_rules:
                notes.append(f"{simplified_rules} alert rules set their contact point directly (simplified routing) and bypass "
                             f"this tree: pass rule_uid to see how a rule's alerts are routed")
        ret["notes"] = notes
        return ret

    def count_simplified_routing_rules(self) -> int:
        """
        The number of rules that set their contact point directly: the sum of the receivers' in use rules counts
        (one request). 0 when the receivers API does not report it.

        :return:
        """

        try:
            return sum(receiver.in_use_rules for receiver in self.init_receivers())
        except GrafanaAPIError:
            return 0

    def get_alert_rule_ids(self) -> dict[int, dict[str, Any]]:
        """
        The rules by numeric id, which old alert annotations reference (alertId): GET /api/v1/provisioning/alert-rules
        returns id and uid (pkg/services/ngalert/api/tooling/definitions/provisioning_alert_rules.go
        ProvisionedAlertRule).

        :return: {id: {"uid", "title"}}
        """

        return {int(rule["id"]): {"uid": rule.get("uid"), "title": rule.get("title")}
                for rule in self.get("v1/provisioning/alert-rules", old_style=True) or []
                if isinstance(rule, dict) and isinstance(rule.get("id"), int)}

    def get_time_intervals(self) -> list[dict[str, Any]]:
        """
        Mute and active time intervals: the TimeInterval resources of notifications.alerting.grafana.app/v1beta1, or
        GET /api/v1/provisioning/mute-timings where that API is not served.

        :return: [{"name", "time_intervals": [{"times": [{"start_time", "end_time"}], "weekdays", "days_of_month",
            "months", "years", "location"}]}]
        """

        try:
            return [item.get("spec") or {} for item in
                    self.get_paginated_items(f"{Receiver.API_VERSION}/namespaces/{self.namespace}/timeintervals")]
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
        return [item for item in self.get("v1/provisioning/mute-timings", old_style=True) or [] if isinstance(item, dict)]

    def get_alert_rule_definition(self, uid: str) -> dict[str, Any]:
        """
        What evaluating a rule needs: from rules.alerting.grafana.app/v1beta1 (get_alert_rule_raw), or from
        GET /api/v1/provisioning/alert-rules/{uid} where that API is not served (e.g. Grafana 12).

        :param uid: rule uid
        :return: {"uid", "title", "condition", "data": [ngalert AlertQuery: refId, queryType, relativeTimeRange {from,
            to} in seconds, datasourceUid, model], "no_data_state", "exec_err_state", "folder_uid", "group", "paused"}
        """

        dict_src = self.get_alert_rule_raw(uid)
        if dict_src is not None:
            rule = AlertRule(dict_src)
            spec = rule.spec or {}
            expressions = spec.get("expressions") or {}
            return {"uid": rule.name, "title": rule.title, "condition": next(
                        (ref_id for ref_id, expression in expressions.items() if isinstance(expression, dict) and expression.get("source")), None),
                    "data": [self._alert_query(ref_id, expression) for ref_id, expression in expressions.items() if isinstance(expression, dict)],
                    "no_data_state": spec.get("noDataState"), "exec_err_state": spec.get("execErrState"),
                    "folder_uid": rule.folder_uid, "group": rule.group, "paused": bool(spec.get("paused"))}
        try:
            provisioned = self.get(f"v1/provisioning/alert-rules/{uid}", old_style=True)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 404:
                raise ValueError(f"Alert rule not found: {uid}, get the uids with list_alert_rules") from error_inst
            raise
        return {"uid": provisioned.get("uid") or uid, "title": provisioned.get("title"), "condition": provisioned.get("condition"),
                "data": provisioned.get("data") or [], "no_data_state": provisioned.get("noDataState"),
                "exec_err_state": provisioned.get("execErrState"), "folder_uid": provisioned.get("folderUID"),
                "group": provisioned.get("ruleGroup"), "paused": bool(provisioned.get("isPaused"))}

    @staticmethod
    def _alert_query(ref_id: str, expression: dict[str, Any]) -> dict[str, Any]:
        """
        An App Platform rule expression as an ngalert AlertQuery: relative time range durations in seconds.

        :param ref_id:
        :param expression: spec["expressions"][ref_id]
        :return:
        """

        time_range = expression.get("relativeTimeRange") or {}
        seconds = {}
        for key in ["from", "to"]:
            try:
                seconds[key] = AlertRule.parse_duration(time_range.get(key) or "0s") // 1000
            except ValueError as error_inst:
                raise ValueError(f"Expression {ref_id}: relativeTimeRange.{key} {time_range.get(key)!r} is not a duration") from error_inst
        return {"refId": ref_id, "queryType": expression.get("queryType") or "",
                "datasourceUid": AlertRule._expression_datasource_uid(expression), "relativeTimeRange": seconds,
                "model": {**(expression.get("model") or {}), "refId": ref_id}}

    def evaluate_alert_queries(self, condition: str | None, data: list[dict[str, Any]],
                               now: str | int | None = None) -> dict[str, Any]:
        """
        Evaluate alert queries and server side expressions without saving anything: POST /api/v1/eval with
        {"condition", "data": [AlertQuery], "now"}. Each query uses its own relative time range.

        :param condition: refId of the alert condition; empty - Grafana takes the last query
        :param data: ngalert AlertQuery list, see get_alert_rule_definition
        :param now: evaluation time, see time_utils. None - now.
        :return: {"results": {refId: {"frames": [...], "error": ...}}}
        """

        body: dict[str, Any] = {"condition": condition or "", "data": data}
        if now not in (None, ""):
            body["now"] = to_iso(parse_time(now))
        try:
            return self.post("v1/eval", body, old_style=True)
        except GrafanaAPIError as error_inst:
            if error_inst.status_code == 400:
                raise GrafanaQueryError(f"Grafana could not evaluate the queries: {self.error_message(error_inst)}",
                                        f"Grafana could not evaluate the queries: {self.full_error_message(error_inst)}") from error_inst
            raise

    def evaluate_alert_rule(self, uid: str, now: str | int | None = None) -> dict[str, Any]:
        """
        Evaluate a rule's queries and expressions as they are now, with the rule's own relative time ranges, through
        /api/v1/eval; where that is not served (404), through /api/ds/query with the widest relative time range.

        :param uid: rule uid
        :param now: evaluation time, see time_utils. None - now.
        :return: {"definition": get_alert_rule_definition(uid), "response": {"results": ...}, "endpoint", "evaluated_at"}
        """

        definition = self.get_alert_rule_definition(uid)
        evaluated_at = parse_time(now) if now not in (None, "") else parse_time("now")
        try:
            response = self.evaluate_alert_queries(definition["condition"], definition["data"], now=to_iso(evaluated_at))
            endpoint = "/api/v1/eval"
        except GrafanaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            ranges = [query.get("relativeTimeRange") or {} for query in definition["data"]]
            end_ms = round(evaluated_at.timestamp() * 1000)
            queries = [{**(query.get("model") or {}), "refId": query.get("refId"),
                        "datasource": dict(self.EXPRESSION_DATASOURCE) if query.get("datasourceUid") in AlertRule.EXPRESSION_DATASOURCE_UIDS
                        else {"uid": query.get("datasourceUid")}} for query in definition["data"]]
            response = self.query_datasources(queries, time_from=end_ms - 1000 * max([int(item.get("from") or 0) for item in ranges] or [0]),
                                              time_to=end_ms - 1000 * min([int(item.get("to") or 0) for item in ranges] or [0]),
                                              allow_partial=True)
            endpoint = "/api/ds/query"
        return {"definition": definition, "response": response, "endpoint": endpoint, "evaluated_at": to_iso(evaluated_at)}

    def get_annotations(self, time_from: str | int = "now-24h", time_to: str | int = "now",  # pylint: disable= too-many-arguments, too-many-positional-arguments
                        dashboard_uid: str | None = None, panel_id: int | None = None, tags: list[str] | None = None,
                        annotation_type: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """
        Annotations, e.g. deploys and alert state changes: GET /api/annotations (from and to in epoch ms, dashboardUID,
        panelId, repeated tags, type "annotation" or "alert", limit).

        :param time_from: see time_utils
        :param time_to:
        :param dashboard_uid:
        :param panel_id:
        :param tags: all of them must match
        :param annotation_type: "annotation" or "alert"
        :param limit:
        :return: annotations: time, timeEnd, text, tags, dashboardUID, panelId, login, alertId, newState, prevState...
        """

        if annotation_type not in (None, "", "annotation", "alert"):
            raise ValueError(f"Invalid annotation type {annotation_type!r}: expected \"annotation\", \"alert\" or empty for both")
        start, end = check_time_range(time_from, time_to)
        params: dict[str, Any] = {"from": round(start.timestamp() * 1000), "to": round(end.timestamp() * 1000), "limit": limit}
        if dashboard_uid:
            params["dashboardUID"] = dashboard_uid
        if panel_id is not None:
            params["panelId"] = panel_id
        if tags:
            params["tags"] = list(tags)
        if annotation_type:
            params["type"] = annotation_type
        return self.get("annotations", old_style=True, params=params)

    def search_dashboards(self, query: str = "", tag: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """
        Dashboards by title and tag: GET /api/search?type=dash-db.

        :param query: title substring
        :param tag:
        :param limit:
        :return: [{"uid", "title", "url", "tags", "folderUid", "folderTitle", ...}]
        """

        params: dict[str, Any] = {"type": "dash-db", "limit": limit}
        if query:
            params["query"] = query
        if tag:
            params["tag"] = tag
        return self.get("search", old_style=True, params=params)

    def find_dashboard_panels(self, text: str, tag: str = "", max_dashboards: int = 100) -> dict[str, Any]:
        """
        Dashboards whose panel titles or target query texts (also measurements, metrics, tables) contain the text,
        case-insensitive. The dashboard models are fetched, each once per call, at most max_dashboards.

        :param text:
        :param tag: only dashboards with this tag
        :param max_dashboards:
        :return: {"matches": [{"dashboard": search hit, "panels": [{"id", "title"}]}], "scanned": count,
            "truncated": more dashboards exist than were scanned}
        """

        hits = self.search_dashboards(tag=tag, limit=max_dashboards + 1)
        needle = text.lower()
        matches = []
        for hit in hits[:max_dashboards]:
            model = self.get_dashboard(hit["uid"]).get("dashboard") or {}
            panels = [{"id": panel.get("id"), "title": panel.get("title")} for panel in self.iterate_panels(model.get("panels"))
                      if any(needle in item.lower() for item in self._strings([panel.get("title"), panel.get("targets")]))]
            if panels:
                matches.append({"dashboard": hit, "panels": panels})
        return {"matches": matches, "scanned": min(len(hits), max_dashboards), "truncated": len(hits) > max_dashboards}

    @staticmethod
    def _strings(value: Any) -> list[str]:
        """
        The string values (not the keys) of a nested value.

        :param value:
        :return:
        """

        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            return [item for element in value for item in GrafanaAPI._strings(element)]
        return []

    @staticmethod
    def build_expression_query(ref_id: str, model: dict[str, Any]) -> dict[str, Any]:
        """
        A server side expression for /api/ds/query: the "__expr__" data source with the expression's model fields, as
        AlertRule.build_server_side_expression and the build_alert_*_expression builders make them.

        :param ref_id:
        :param model: e.g. {"type": "math", "expression": "$A > 0"}, {"type": "reduce", "expression": "A", "reducer": "last"}
        :return:
        """

        if model.get("type") not in GrafanaAPI.EXPRESSION_TYPES:
            raise ValueError(f"Expression {ref_id}: \"type\" must be one of {GrafanaAPI.EXPRESSION_TYPES}, got {model.get('type')!r}")
        return {**{key: value for key, value in model.items() if key not in ("refId", "datasource")},
                "refId": ref_id, "datasource": {"type": "__expr__", "uid": "__expr__"}}

    def build_queries(self, specs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """
        /api/ds/query queries from {"ref_id", "datasource_uid", "query", "extra"} specs: data source queries with
        build_query, "__expr__" ones with build_expression_query (the query text is the expression when extra has none).

        :param specs: 1 to 50, unique ref_ids
        :return: (queries, {data source uid: data source})
        """

        if not isinstance(specs, list) or not 1 <= len(specs) <= 50:
            raise ValueError("queries must be a list of 1 to 50 {\"ref_id\", \"datasource_uid\", \"query\", \"extra\"}")
        queries: list[dict[str, Any]] = []
        datasources: dict[str, dict[str, Any]] = {}
        for spec in specs:
            ref_id, datasource_uid = (spec.get("ref_id"), spec.get("datasource_uid")) if isinstance(spec, dict) else (None, None)
            if not ref_id or not datasource_uid or ref_id in [query["refId"] for query in queries]:
                raise ValueError(f"Each query needs a unique ref_id and a datasource_uid, got {spec!r}")
            extra = dict(spec.get("extra") or {})
            if datasource_uid in AlertRule.EXPRESSION_DATASOURCE_UIDS:
                if spec.get("query") and "expression" not in extra:
                    extra["expression"] = spec["query"]
                queries.append(self.build_expression_query(ref_id, extra))
                continue
            if datasource_uid not in datasources:
                datasources[datasource_uid] = self.get_datasource(datasource_uid)
            queries.append(self.build_query(datasources[datasource_uid], spec.get("query") or "", ref_id=ref_id, extra=extra))
        return queries, datasources

    def get_variable_options(self, dashboard_uid: str, name: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        The valid values of a dashboard template variable, with the other variables resolved (their current values and
        the overrides). custom: its comma separated query; constant and textbox: the value; interval: the intervals;
        datasource: the data sources of the plugin type; query: InfluxQL and SQL queries through /api/ds/query, CloudWatch
        queries through the data source resources. The variable's regex filter and sort are applied.

        :param dashboard_uid:
        :param name:
        :param variables: overrides of the other variables, {name: value or [values]}
        :return: {"name", "type", "options": [{"text", "value"}], "current": {"text", "value"}, "current_is_valid",
            "fallback_value": what get_panel_data uses instead of an invalid saved value (validate_current), else None,
            "multi", "include_all", "warnings"}
        """

        dashboard = self.get_dashboard(dashboard_uid)["dashboard"]
        template = TemplateVariables(dashboard, variables, resolver=self.variable_options_resolver(dashboard))
        model = template.models.get(name)
        if model is None:
            raise ValueError(f"Variable {name} not found in dashboard {dashboard_uid}, its variables: {sorted(template.models)}")
        options = self.resolve_variable_options(model, template, dashboard)
        current = model.get("current") or {}
        current_is_valid, fallback_value = self.check_current_value(model, options)
        return {"name": name, "type": model.get("type"), "options": options,
                "current": {"text": current.get("text"), "value": current.get("value")}, "current_is_valid": current_is_valid,
                "fallback_value": fallback_value, "multi": bool(model.get("multi")), "include_all": bool(model.get("includeAll")),
                "warnings": template.warnings}

    @staticmethod
    def check_current_value(model: dict[str, Any], options: list[dict[str, str]]) -> tuple[bool, Any]:
        """
        Whether a variable's saved value is valid, and what Grafana uses instead (validate_current, query, custom and
        datasource variables). Other types: valid when every value is an option's value or text.

        :param model:
        :param options:
        :return: (current_is_valid, fallback_value: None when valid)
        """

        current = model.get("current") or {}
        current_value = current.get("value")
        if model.get("type") == "constant":
            return True, None
        if model.get("type") in VALIDATED_VARIABLE_TYPES:
            fallback, _, how = validate_current(model, options, current_value, current.get("text"))
            return not how, fallback if how else None
        current_values = [str(item) for item in (current_value if isinstance(current_value, list) else [current_value])
                          if item not in (None, ALL_VALUE)]
        valid = {option["value"] for option in options} | {option["text"] for option in options}
        if TemplateVariables.is_all(current_value):
            return bool(model.get("includeAll")), None
        return bool(current_values) and all(value in valid for value in current_values), None

    def variable_options_resolver(self, dashboard: dict[str, Any]) -> Callable[[dict[str, Any], TemplateVariables], list[dict[str, str]]]:
        """
        The $__all resolver of TemplateVariables: resolve_variable_options with the dashboard.

        :param dashboard:
        :return:
        """

        def resolver(model: dict[str, Any], template: TemplateVariables) -> list[dict[str, str]]:
            return self.resolve_variable_options(model, template, dashboard)

        return resolver

    def resolve_variable_options(self, model: dict[str, Any], template: TemplateVariables,
                                 dashboard: dict[str, Any]) -> list[dict[str, str]]:
        """
        A variable's options, see get_variable_options.

        :param model: the variable's model from the dashboard
        :param template: the other variables
        :param dashboard: its time range is used by the variable queries
        :return: [{"text", "value"}], unique values
        """

        variable_type, name = model.get("type"), model.get("name")
        if variable_type in ("custom", "interval"):
            options = parse_custom_query(model.get("query"))
        elif variable_type in ("constant", "textbox"):
            value = (model.get("current") or {}).get("value") if variable_type == "textbox" else None
            value = model.get("query") if value in (None, "") else value
            options = [] if value in (None, "") else [{"text": str(value), "value": str(value)}]
        elif variable_type == "datasource":
            options = [{"text": str(datasource.dict_src.get("name")), "value": str(datasource.dict_src.get("uid"))}
                       for datasource in self.init_datasources() if datasource.dict_src.get("type") == model.get("query")]
        elif variable_type == "query":
            options = self._query_variable_options(model, template, dashboard)
        else:
            raise ValueError(f"Variable {name} has the type {variable_type!r}, whose values can not be listed: pass them "
                             f"explicitly, variables={{'{name}': [...]}}")
        if variable_type in ("query", "datasource"):
            options = self._filter_variable_options(options, model.get("regex"), template)
        unique: dict[str, dict[str, str]] = {}
        for option in self._sort_variable_options(options, model.get("sort")):
            unique.setdefault(option["value"], option)
        return list(unique.values())

    def _query_variable_options(self, model: dict[str, Any], template: TemplateVariables,
                                dashboard: dict[str, Any]) -> list[dict[str, str]]:
        """
        A query variable's options: InfluxQL and SQL through /api/ds/query in the dashboard's time range, CloudWatch
        through its resources.

        :param model:
        :param template:
        :param dashboard:
        :return:
        """

        name = model.get("name")
        datasource = self.resolve_datasource(model.get("datasource"), template)
        if datasource.get("type") == "cloudwatch":
            return self._cloudwatch_variable_options(datasource, model.get("query"), template)
        kind = datasource_kind(datasource.get("type"))
        if kind not in ("sql", "influxdb"):
            raise ValueError(f"Variable {name}: query variables of data source type {datasource.get('type')!r} are not "
                             f"supported, pass the values explicitly, variables={{'{name}': [...]}}")
        query = model.get("query")
        text = query.get("query") or query.get("rawSql") if isinstance(query, dict) else query
        if not isinstance(text, str) or not text:
            raise ValueError(f"Variable {name} has no query")
        time_range = dashboard.get("time") or {}
        response = self.query_datasources([self.build_query(datasource, template.interpolate_string(text, kind))],
                                          time_from=time_range.get("from") or "now-6h", time_to=time_range.get("to") or "now",
                                          allow_partial=True)
        result = (response.get("results") or {}).get("A") or {}
        if result.get("error"):
            raise ValueError(f"Variable {name}: its query failed: {result['error']}")
        return self._frame_options(result.get("frames") or [])

    @staticmethod
    def _frame_options(frames: list[dict[str, Any]]) -> list[dict[str, str]]:
        """
        Options from query result frames: the __text / __value columns (SQL), else the "value" column (InfluxQL SHOW
        TAG VALUES), else the first column that is not a time.

        :param frames:
        :return:
        """

        options = []
        for frame in frames:
            fields = (frame.get("schema") or {}).get("fields") or []
            columns = (frame.get("data") or {}).get("values") or []
            names = [str(field.get("name") or "").lower() for field in fields]
            candidates = [index for index, field in enumerate(fields) if field.get("type") != "time"] or list(range(len(fields)))
            if not candidates:
                continue
            value_index = names.index("__value") if "__value" in names else names.index("value") if "value" in names else candidates[0]
            text_index = names.index("__text") if "__text" in names else value_index
            if max(value_index, text_index) >= len(columns):
                continue
            options += [{"text": str(text), "value": str(value)}
                        for text, value in zip(columns[text_index], columns[value_index]) if value is not None]
        return options

    @staticmethod
    def parse_cloudwatch_variable_query(query: Any) -> dict[str, Any]:
        """
        A CloudWatch variable query as a structured query {"queryType": "regions", "namespaces", "metrics",
        "dimensionKeys", "dimensionValues", "logGroups" or "statistics", "region", "namespace", "metricName",
        "dimensionKey", "dimensionFilters", "logGroupPrefix"}. Legacy strings: regions(), namespaces(),
        metrics(namespace[, region]), dimension_keys(namespace[, region]),
        dimension_values(region, namespace, metric, dimension key[, filters JSON]), statistics().

        :param query:
        :return:
        """

        if isinstance(query, dict):
            return dict(query)
        match = re.fullmatch(r"\s*(\w+)\((.*)\)\s*", query, re.DOTALL) if isinstance(query, str) else None
        if match is None:
            raise ValueError(f"Unsupported CloudWatch variable query {query!r}")
        function, arguments = match.group(1), match.group(2)
        if function in ("regions", "namespaces", "statistics"):
            return {"queryType": function}
        parts = [part.strip() for part in arguments.split(",", 4)] if arguments.strip() else []
        unquoted = [part.strip("'\"") for part in parts]
        if function in ("metrics", "dimension_keys") and unquoted:
            return {"queryType": "metrics" if function == "metrics" else "dimensionKeys", "namespace": unquoted[0],
                    "region": unquoted[1] if len(unquoted) > 1 else "default"}
        if function == "dimension_values" and len(parts) >= 4:
            try:
                filters = json.loads(parts[4]) if len(parts) > 4 and parts[4] else {}
            except ValueError as error_inst:
                raise ValueError(f"CloudWatch variable query {query!r}: the dimension filters are not JSON") from error_inst
            return {"queryType": "dimensionValues", "region": unquoted[0], "namespace": unquoted[1], "metricName": unquoted[2],
                    "dimensionKey": unquoted[3], "dimensionFilters": filters}
        raise ValueError(f"Unsupported CloudWatch variable query {query!r}: supported are regions(), namespaces(), "
                         f"metrics(), dimension_keys(), dimension_values(), statistics() and the structured query types")

    def _cloudwatch_variable_options(self, datasource: dict[str, Any], query: Any,
                                     template: TemplateVariables) -> list[dict[str, str]]:
        """
        A CloudWatch variable's options from the data source resources: /regions, /namespaces, /metrics,
        /dimension-keys, /dimension-values, /log-groups (value arn, text name). Statistics are fixed.

        :param datasource:
        :param query:
        :param template:
        :return:
        """

        request = self.parse_cloudwatch_variable_query(query)
        query_type = request.get("queryType")
        if query_type == "statistics":
            return [{"text": statistic, "value": statistic} for statistic in self.CLOUDWATCH_STATISTICS]

        def field(key: str) -> Any:
            value = request.get(key)
            return template.single_value(value, key) if isinstance(value, str) else value

        if query_type in ("regions", "namespaces"):
            endpoint, params = query_type, {}
        elif query_type == "metrics":
            endpoint, params = "metrics", {"region": field("region") or "default", "namespace": field("namespace")}
        elif query_type in ("dimensionKeys", "dimensionValues"):
            endpoint = "dimension-keys" if query_type == "dimensionKeys" else "dimension-values"
            params = {"region": field("region") or "default", "namespace": field("namespace"), "metricName": field("metricName")}
            if query_type == "dimensionValues":
                params["dimensionKey"] = field("dimensionKey")
            filters = self._cloudwatch_dimension_filters(request.get("dimensionFilters"), template)
            if filters:
                params["dimensionFilters"] = json.dumps(filters)
        elif query_type == "logGroups":
            endpoint, params = "log-groups", {"region": field("region") or "default", "logGroupNamePrefix": field("logGroupPrefix"),
                                              "listAllLogGroups": "true"}
        else:
            raise ValueError(f"CloudWatch variable queries of type {query_type!r} are not supported: pass the values explicitly")
        items = self.get(f"datasources/uid/{datasource['uid']}/resources/{endpoint}", old_style=True,
                         params={key: value for key, value in params.items() if value not in (None, "")} or None)
        options = []
        for item in items or []:
            value = item.get("value") if isinstance(item, dict) else item
            if isinstance(value, dict):
                options.append({"text": str(value.get("name") or value.get("arn")), "value": str(value.get("arn") or value.get("name"))})
            elif value is not None:
                options.append({"text": str(value), "value": str(value)})
        return options

    @staticmethod
    def _cloudwatch_dimension_filters(filters: Any, template: TemplateVariables) -> dict[str, list[str]]:
        """
        Dimension filters as the CloudWatch resources take them: {key: [values]}, variables expanded.

        :param filters:
        :param template:
        :return:
        """

        ret: dict[str, list[str]] = {}
        for key, value in (filters if isinstance(filters, dict) else {}).items():
            values = []
            for item in value if isinstance(value, list) else [value]:
                name = template.reference(item)
                values += template.values_of(name) if name is not None else [template.interpolate_string(str(item), "glob")]
            ret[template.single_value(str(key), "dimension key")] = values
        return ret

    @staticmethod
    def _filter_variable_options(options: list[dict[str, str]], regex: Any, template: TemplateVariables) -> list[dict[str, str]]:
        """
        A variable's regex filter, as Grafana applies it to the option texts: "/pattern/flags"; a capture group, or
        the named groups text and value, give the option.

        :param options:
        :param regex:
        :param template:
        :return:
        """

        if not isinstance(regex, str) or not regex:
            return options
        regex = template.interpolate_string(regex, "influxdb")
        match = re.fullmatch(r"/(.*)/([a-z]*)", regex, re.DOTALL)
        pattern, flags = (match.group(1), match.group(2)) if match else (regex, "")
        try:
            compiled = re.compile(re.sub(r"\(\?<(?![=!])", "(?P<", pattern), re.IGNORECASE if "i" in flags else 0)
        except re.error as error_inst:
            raise ValueError(f"The variable regex {regex!r} is not valid: {error_inst}") from error_inst
        ret = []
        for option in options:
            found = compiled.search(option["text"])
            if found is None:
                continue
            groups = found.groupdict()
            if groups.get("value") or groups.get("text"):
                ret.append({"text": groups.get("text") or groups.get("value") or "", "value": groups.get("value") or groups.get("text") or ""})
            elif found.groups():
                if found.group(1) is not None:
                    ret.append({"text": found.group(1), "value": found.group(1)})
            else:
                ret.append(option)
        return ret

    @staticmethod
    def _sort_variable_options(options: list[dict[str, str]], sort: Any) -> list[dict[str, str]]:
        """
        Grafana's variable sort: 1/2 alphabetical, 3/4 numerical, 5/6 alphabetical case-insensitive, 7/8 natural; even
        values descending. Other values keep the order.

        :param options:
        :param sort:
        :return:
        """

        def number(text: str) -> float:
            found = re.search(r"-?\d+(?:\.\d+)?", text)
            return float(found.group(0)) if found else float("-inf")

        def natural(text: str) -> list[Any]:
            return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.split(r"(\d+)", text) if part]

        keys: dict[int, Callable[[dict[str, str]], Any]] = {
            1: lambda option: option["text"], 3: lambda option: number(option["text"]),
            5: lambda option: option["text"].lower(), 7: lambda option: natural(option["text"])}
        if not isinstance(sort, int) or isinstance(sort, bool) or sort not in range(1, 9):
            return options
        return sorted(options, key=keys[sort - 1 + sort % 2], reverse=sort % 2 == 0)
