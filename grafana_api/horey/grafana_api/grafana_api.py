"""
Grafana api
"""
# pylint: disable= too-many-lines

import copy
import json
import re
import time
from typing import Any, Callable, TypeVar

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
from horey.grafana_api.receiver import Receiver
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


class GrafanaAPI:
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

        # A trailing "/" would make the request paths start with "//", which Grafana answers with 404.
        self.base_address = configuration.server_address.rstrip("/")
        # Without the credentials, to build links.
        self.public_address = configuration.server_address.rstrip("/")
        self.token = configuration.token

        if configuration.token is None:
            # todo: generate token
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

    def put(self, request_path, data, params=None):
        """
        Execute post call
        @param request_path:
        @param params: URL query parameters
        @return:
        """
        return self._request("put", request_path, data=data, params=params).json()

    def delete(self, request_path, params=None):
        """
        Execute delete call
        @param request_path:
        @param params: URL query parameters
        @return:
        """
        return self._request("delete", request_path, params=params, expected=(200, 202)).json()

    def _request(self, method: str, request_path: str, data: Any = None, old_style: bool = False,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 params: dict[str, Any] | None = None, expected: tuple[int, ...] = (200, 201)) -> requests.Response:
        """
        Send the request, raise GrafanaAPIError on an unexpected status code.

        :param method: get, post, put or delete
        :param request_path: relative path. Errors and logs get only it, the full URL may hold credentials.
        :param data: JSON body of post and put.
        :param old_style: /api/ instead of /apis/
        :param params: URL query parameters, sent with requests' params.
        :param expected: accepted status codes
        :return:
        """

        headers = {"Content-Type": "application/json"}
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"
        kwargs: dict[str, Any] = {"headers": headers, "timeout": 60, "params": params}
        if method in ["post", "put"]:
            kwargs["data"] = json.dumps(data)
        response = getattr(requests, method)(self.create_request(request_path, old_style=old_style), **kwargs)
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

        items: list[dict[str, Any]] = []
        continue_token = None
        while True:
            page_params = {"limit": page_size, **(params or {})}
            if continue_token:
                page_params["continue"] = continue_token
            response = self.get(request_path, params=page_params)
            items.extend(response.get("items") or [])
            next_continue_token = (response.get("metadata") or {}).get("continue")
            if not next_continue_token:
                return items
            if next_continue_token == continue_token:
                raise RuntimeError(f"Listing {request_path} returned the same continue token twice")
            continue_token = next_continue_token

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

    def query_datasources(self, queries, time_from="now-1h", time_to="now"):
        """
        Run queries through the data source backends: POST /api/ds/query.

        @param queries: query dicts, each with refId and datasource {"uid": ...} and the data source specific fields.
        @param time_from: epoch ms or relative, e.g. "now-6h".
        @param time_to:
        @return: {"results": {refId: {"frames": [...], "error": ...}}}
        """

        return self.post("ds/query", {"queries": queries, "from": str(time_from), "to": str(time_to)},
                         old_style=True)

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
        Template variables values: the dashboard's current values, overridden by the given ones.

        @param dashboard: dashboard JSON model.
        @param overrides: {name: value or [values]}
        @return: {name: value or [values]}
        """

        ret = {}
        for variable in (dashboard.get("templating") or {}).get("list", []):
            current = (variable.get("current") or {}).get("value")
            if current in ["$__all", ["$__all"]]:
                current = variable.get("allValue") or [option.get("value") for option in variable.get("options", [])
                                                       if option.get("value") != "$__all"]
            ret[variable["name"]] = current
        ret.update(overrides or {})
        return ret

    @staticmethod
    def interpolate(text, variables, sql=False):
        """
        Replace $name, ${name}, ${name:format} and [[name]] with the values. Grafana's own $__ macros are kept,
        the data source backend expands them.

        @param text: string, or dict/list - interpolated recursively.
        @param variables: {name: value or [values]}
        @param sql: multi values formatted as 'a','b' instead of the regex (a|b).
        @return:
        """

        if isinstance(text, dict):
            return {key: GrafanaAPI.interpolate(value, variables, sql=sql) for key, value in text.items()}
        if isinstance(text, list):
            return [GrafanaAPI.interpolate(value, variables, sql=sql) for value in text]
        if not isinstance(text, str):
            return text

        def format_value(value):
            if not isinstance(value, list):
                return str(value)
            if len(value) == 1:
                return str(value[0])
            if sql:
                return ",".join(f"'{item}'" for item in value)
            return "(" + "|".join(str(item) for item in value) + ")"

        for name in sorted(variables, key=len, reverse=True):
            if name.startswith("__"):
                continue
            value = format_value(variables[name])
            text = re.sub(r"\$\{" + re.escape(name) + r"(:[^}]*)?\}", lambda _, value=value: value, text)
            text = text.replace(f"[[{name}]]", value)
            text = re.sub(r"\$" + re.escape(name) + r"\b", lambda _, value=value: value, text)
        return text

    def resolve_datasource(self, datasource_ref, variables):
        """
        Data source dict from a panel/target reference: {"uid": ..., "type": ...}, a uid or name string,
        or a template variable ("${DS}").

        @param datasource_ref:
        @param variables:
        @return:
        """

        if isinstance(datasource_ref, dict):
            datasource_ref = datasource_ref.get("uid")
        if datasource_ref is None:
            raise ValueError("The panel has no data source, the default data source is not resolved")
        datasource_ref = self.interpolate(datasource_ref, variables)
        if not self.datasources:
            self.init_datasources()
        for datasource in self.datasources:
            if datasource_ref in [datasource.dict_src.get("uid"), datasource.dict_src.get("name")]:
                return datasource.dict_src
        raise ValueError(f"Data source not found: {datasource_ref}")

    def get_panel_data(self, dashboard_uid, panel_id, time_from="now-1h", time_to="now", variables=None,
                       max_data_points=1000):
        """
        Run a dashboard panel's queries with the dashboard variables.

        @param dashboard_uid:
        @param panel_id:
        @param time_from:
        @param time_to:
        @param variables: {name: value or [values]} overriding the dashboard's current values.
        @param max_data_points:
        @return: (panel dict, queries sent, ds/query response)
        """

        dashboard = self.get_dashboard(dashboard_uid)["dashboard"]
        for panel in self.iterate_panels(dashboard.get("panels")):
            if panel.get("id") == panel_id:
                break
        else:
            raise ValueError(f"Panel {panel_id} not found in dashboard {dashboard_uid}")

        variable_values = self.get_variable_values(dashboard, variables)
        queries = []
        for target in panel.get("targets") or []:
            if target.get("hide"):
                continue
            datasource = self.resolve_datasource(target.get("datasource") or panel.get("datasource"),
                                                 variable_values)
            is_sql = "sql" in (datasource.get("type") or "") or datasource.get("type") in ["postgres", "mssql"]
            query = self.interpolate(target, variable_values, sql=is_sql)
            query["datasource"] = {"uid": datasource["uid"], "type": datasource.get("type")}
            query["maxDataPoints"] = max_data_points
            queries.append(query)
        if not queries:
            raise ValueError(f"Panel {panel_id} has no queries")
        return panel, queries, self.query_datasources(queries, time_from=time_from, time_to=time_to)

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
        Init dashboards
        @return:
        """

        ret = self.get("dashboard.grafana.app/v1beta1/namespaces/default/dashboards")
        self.dashboards = [Dashboard(dict_src) for dict_src in ret["items"]]
        return self.dashboards

    def init_folders(self) -> list[Folder]:
        """
        Init folders, all the pages.
        @return:
        """

        self.folders = [Folder(dict_src) for dict_src in self.get_paginated_items(self._folders_path())]
        return self.folders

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

        :param desired_rules: the complete set, the group index follows the list order. Folder and group are set here.
            Empty with delete_stale - delete the whole group.
        :param folder_uid:
        :param group: the group's rules have the same trigger.interval.
        :param delete_stale: delete the group's rules missing in desired_rules.
        :param dry_run: the server validates the writes but stores nothing.
        :return: {"created": [names], "updated": [...], "unchanged": [...], "deleted": [...]}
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

        logger.info(f"Provisioned alert rules folder={folder_uid} group={group}: "
                    f"{' '.join(f'{key}={len(names)}' for key, names in ret.items())}")
        return ret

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
