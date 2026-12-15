"""
Grafana api
"""

import json
import re
import time

import requests
from horey.h_logger import get_logger
from horey.grafana_api.grafana_api_configuration_policy import (
    GrafanaAPIConfigurationPolicy,
)
from horey.grafana_api.dashboard import Dashboard
from horey.grafana_api.data_source import DataSource

from horey.grafana_api.folder import Folder
from horey.replacement_engine.replacement_engine import ReplacementEngine

logger = get_logger()


class GrafanaAPI:
    """
    API to work with Grafana 8 API
    """

    def __init__(self, configuration: GrafanaAPIConfigurationPolicy = None):
        self.dashboards = []
        self.folders = []
        self.datasources = []
        self.rule_namespaces = {}

        self.base_address = configuration.server_address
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

    def get(self, request_path, old_style=False):
        """
        Execute get call
        @param request_path:
        @return:
        """
        request = self.create_request(request_path, old_style=old_style)
        headers = {"Content-Type": "application/json"}

        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"

        response = requests.get(request, headers=headers, timeout=60)
        if response.status_code not in [200, 201]:
            raise RuntimeError(
                f"Request to grafana api returned an error {response.status_code}, the response is:\n{response.text}"
            )
        logger.info(f"Response.Raw: '{response.raw}'")
        return response.json()

    def post(self, request_path, data, old_style=False):
        """
        Execute post call
        @param request_path:
        @param data:
        @param old_style: /api/ instead of /apis/
        @return:
        """
        request = self.create_request(request_path, old_style=old_style)
        headers = {"Content-Type": "application/json"}

        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"

        response = requests.post(request, data=json.dumps(data), headers=headers, timeout=60)

        if response.status_code not in [200, 201]:
            raise RuntimeError(
                f"Request to grafana api returned an error {response.status_code}, the response is:\n{response.text}"
            )
        return response.json()

    def put(self, request_path, data):
        """
        Execute post call
        @param request_path:
        @return:
        """
        request = self.create_request(request_path)
        headers = {"Content-Type": "application/json"}

        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"

        response = requests.put(request, data=json.dumps(data), headers=headers, timeout=60)

        if response.status_code not in [200, 201]:
            raise RuntimeError(
                f"Request to grafana api returned an error {response.status_code}, the response is:\n{response.text}"
            )
        return response.json()

    def delete(self, request_path):
        """
        Execute delete call
        @param request_path:
        @return:
        """
        request = self.create_request(request_path)
        headers = {"Content-Type": "application/json"}

        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"

        response = requests.delete(request, headers=headers, timeout=60)
        if response.status_code not in [200, 201]:
            raise RuntimeError(
                f"Request to grafana api returned an error {response.status_code}, the response is:\n{response.text}"
            )
        return response.json()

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

    def init_rule_namespaces(self):
        """
        Init rule namespaces (folders?) and the rules in them.
        @return:
        """
        # The ruler API is served under /api/, not the Kubernetes style /apis/.
        for name, dict_src in self.get("ruler/grafana/api/v1/rules", old_style=True).items():
            self.rule_namespaces[name] = dict_src
        return self.rule_namespaces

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
        raise NotImplementedError("New folder creation")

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

    def create_rule_raw(self, dict_request, namespace):
        """
        Create the dashboard from raw dict
        @param dict_dashboard:
        @return: None
        """
        self.post(f"ruler/grafana/api/v1/rules/{namespace}", dict_request)
        logger.info(f"Created Alerts '{'a'}'")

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
        Init dashboards
        @return:
        """

        ret = self.get("folder.grafana.app/v1beta1/namespaces/default/folders")
        self.folders = [Folder(dict_src) for dict_src in ret["items"]]
        return self.folders
