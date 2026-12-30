"""
Shamelessly stolen from:
https://github.com/lukecyca/pyzabbix
https://www.zabbix.com/documentation/current/en/manual/api/reference/host

"""

import requests
import json
from horey.h_logger import get_logger
from horey.zabbix_api.zabbix_api_configuration_policy import (
    ZabbixAPIConfigurationPolicy,
)
from horey.zabbix_api.host import Host

logger = get_logger()


class ZabbixAPIException(Exception):
    """generic zabbix api exception
    code list:
         -32700 - invalid JSON. An error occurred on the server while parsing the JSON text (typo, wrong quotes, etc.)
         -32600 - received JSON is not a valid JSON-RPC Request
         -32601 - requested remote-procedure does not exist
         -32602 - invalid method parameters
         -32603 - Internal JSON-RPC error
         -32400 - System error
         -32300 - Transport error
         -32500 - Application error
    """

    def __init__(self, *args, **kwargs):
        super(ZabbixAPIException, self).__init__(*args)

        self.error = kwargs.get("error", None)


class ZabbixAPI:
    """
    Main class

    """

    def __init__(self, configuration: ZabbixAPIConfigurationPolicy = None):
        if configuration.session is not None:
            self.session = configuration.session
        else:
            self.session = requests.Session()

        # Default headers for all requests
        self.session.headers.update(
            {
                "Content-Type": "application/json-rpc",
                "User-Agent": "python/pyzabbix"
            }
        )

        self.configuration = configuration
        self.auth = ""
        self.id = 0

        self.timeout = configuration.timeout

        self.url = configuration.url
        logger.info(f"JSON-RPC Server Endpoint: {self.url}")
        self.hosts = None

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception_value, traceback):
        if isinstance(exception_value, (ZabbixAPIException, type(None))):
            if self.is_authenticated:
                self.user.logout()
            return True

    def check_authentication(self):
        """Convenience method for calling user.checkAuthentication of the current session"""
        return self.user.checkAuthentication(sessionid=self.auth)

    @property
    def is_authenticated(self):
        """
        Checks if auth works.

        :return:
        """

        try:
            self.user.checkAuthentication(sessionid=self.auth)
        except ZabbixAPIException:
            return False
        return True

    def confimport(self, confformat="", source="", rules=""):
        """Alias for configuration.import because it clashes with
        Python's import reserved keyword
        :param rules:
        :param source:
        :param confformat:
        """

        return self.do_request(
            method="configuration.import",
            params={"format": confformat, "source": source, "rules": rules},
        )["result"]

    def api_version(self):
        """
        Standard.

        :return:
        """

        return self.apiinfo.version()

    def login(self):
        """
        Get tmp auth
        :return:
        """

        try:
            return self.lgged_in
        except AttributeError:
            pass

        ret = self.post("user.login", params={"username": "Admin", "password": self.configuration.password})
        self.session.headers.update(
            {
                "Content-Type": "application/json-rpc",
                "User-Agent": "python/pyzabbix",
                "Authorization": f"Bearer {ret}"
            }
        )

        setattr(self, "lgged_in", True)

    def post(self, method, params=None):
        """
        Standard get.
        :param params:
        :return:
        """
        self.id += 1

        request_json = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": self.id,
        }
        response = self.session.post(
            self.url, data=json.dumps(request_json), timeout=self.timeout
        )
        response.raise_for_status()
        dict_response = json.loads(response.text)

        if "error" in dict_response:
            raise RuntimeError(f"Request {method=} returned {dict_response.get('error')}")

        return dict_response["result"]

    def do_request(self, method, params=None):
        """
        Perform post request.

        :param method:
        :param params:
        :return:
        """

        request_json = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": self.id,
        }

        # We don't have to pass the auth token if asking for the apiinfo.version or user.checkAuthentication
        if (
                self.auth
                and method != "apiinfo.version"
                and method != "user.checkAuthentication"
        ):
            request_json["auth"] = self.auth

        logger.debug(
            "Sending: %s", json.dumps(request_json, indent=4, separators=(",", ": "))
        )
        response = self.session.post(
            self.url, data=json.dumps(request_json), timeout=self.timeout
        )
        logger.debug("Response Code: %s", str(response.status_code))

        # NOTE: Getting a 412 response code means the headers are not in the
        # list of allowed headers.
        response.raise_for_status()

        if not len(response.text):
            raise ZabbixAPIException("Received empty response")

        try:
            response_json = json.loads(response.text)
        except ValueError:
            raise ZabbixAPIException("Unable to parse json: %s" % response.text)
        logger.debug(
            "Response Body: %s",
            json.dumps(response_json, indent=4, separators=(",", ": ")),
        )

        self.id += 1

        if "error" in response_json:  # some exception
            if (
                    "data" not in response_json["error"]
            ):  # some errors don't contain 'data': workaround for ZBX-9340
                response_json["error"]["data"] = "No data"
            msg = "Error {code}: {message}, {data}".format(
                code=response_json["error"]["code"],
                message=response_json["error"]["message"],
                data=response_json["error"]["data"],
            )
            raise ZabbixAPIException(
                msg, response_json["error"]["code"], error=response_json["error"]
            )

        return response_json

    def init_hosts(self):
        """
        Fetch hosts.

        :return:
        """

        self.login()

        host_dicts = self.post("host.get", params={"selectHostGroups": "extend", "selectInterfaces": [
            "interfaceid",
            "ip",
            "type",
            "main",
            "useip",
            "dns",
            "port",
        ], "selectParentTemplates": ["templateid", "name"]})

        self.hosts = [Host(host_dict) for host_dict in host_dicts]
        return self.hosts

    def init_templates(self):
        """
        Fetch templates
        :return:
        """

        self.login()
        return self.template.get()

    def raw_create_host(self, dict_request):
        """
        Create host using prepared request.

        :param dict_request:
        :return:
        """

        logger.info(f"Raw create Zabbix host: {dict_request['host']}")
        response = self.post("host.create", params=dict_request)
        logger.info(response)
        return response

    def raw_update_host(self, dict_request):
        """
        Update host using ready request.

        :param dict_request:
        :return:
        """

        logger.info(f"Raw update Zabbix host: {dict_request['hostid']}")
        response = self.post("host.update", params=dict_request)
        logger.info(response)
        return response

    def get_host_id(self, host_src):
        """
        Find host id by hostname.

        :param host_src:
        :return:
        """

        self.init_hosts()
        for host in self.hosts:
            if host.host == host_src.host:
                return host.id
        raise RuntimeError(f"Host not found {host_src.host}")

    def delete_host(self, host_src):
        """
        Remove host by hostname.

        :param host_src:
        :return:
        """

        self.init_hosts()
        for host in self.hosts:
            if host.host == host_src.host:
                self.raw_delete_host(host.generate_delete_request())
                return True
        return True

    def raw_delete_host(self, request):
        """
        Delete host using ready request.

        :param request:
        :return:
        """

        logger.info(f"Raw delete Zabbix host: {request}")
        response = self.host.delete(*request)
        logger.info(response)
        return response

    def provision_host(self, desired_host: Host):
        """
        Create or update a host.

        :param desired_host:
        :return:
        """
        logger.info(f"Provisioning Zabbix host: {desired_host.name}")
        self.init_hosts()
        for existing_host in self.hosts:
            if existing_host.name == desired_host.name:
                response = self.raw_update_host(desired_host.generate_update_request())
                break
        else:
            response = self.raw_create_host(desired_host.generate_create_request())

        return response

    def get_host_ids(self, host_name):
        """
        Host ids by the technical host name ("host" field), exact match.

        :param host_name:
        :return:
        """

        self.login()
        hosts = self.post("host.get", params={"filter": {"host": [host_name]}, "output": ["hostid"]})
        if not hosts:
            raise RuntimeError(f"Zabbix host not found: {host_name}")
        return [host["hostid"] for host in hosts]

    def get_items(self, host_name=None, key_contains=None, name_contains=None, limit=200):
        """
        Fetch items (metrics) with their last values.

        :param host_name: technical host name. None - all hosts.
        :param key_contains: substring of the item key, e.g. "vfs.dev.read.await".
        :param name_contains: substring of the item name.
        :param limit:
        :return: item.get dicts.
        """

        self.login()
        params = {"output": ["itemid", "hostid", "name", "key_", "value_type", "units", "lastvalue", "lastclock",
                             "prevvalue", "state", "status", "error", "delay", "history", "trends", "templateid"],
                  "selectHosts": ["host"], "sortfield": "name", "limit": limit}
        if host_name:
            params["hostids"] = self.get_host_ids(host_name)
        search = {}
        if key_contains:
            search["key_"] = key_contains
        if name_contains:
            search["name"] = name_contains
        if search:
            params["search"] = search
            params["searchByAny"] = False
        return self.post("item.get", params=params)

    def get_history(self, item_ids, time_from, time_till, limit=1000):
        """
        Fetch item history values, oldest first.
        history.get takes one value type per call: the items are grouped by their value_type.

        :param item_ids:
        :param time_from: unix seconds.
        :param time_till: unix seconds.
        :param limit: max values per value type, the newest kept.
        :return: {itemid: {"item": item dict, "values": [[clock, value], ...]}}
        """

        self.login()
        items = self.post("item.get", params={"itemids": list(item_ids),
                                              "output": ["itemid", "name", "key_", "value_type", "units"],
                                              "selectHosts": ["host"]})
        if not items:
            raise RuntimeError(f"Zabbix items not found: {item_ids}")

        ret = {item["itemid"]: {"item": item, "values": []} for item in items}
        item_ids_by_type = {}
        for item in items:
            item_ids_by_type.setdefault(int(item["value_type"]), []).append(item["itemid"])

        for value_type, type_item_ids in item_ids_by_type.items():
            history = self.post("history.get", params={"history": value_type, "itemids": type_item_ids,
                                                       "time_from": int(time_from), "time_till": int(time_till),
                                                       "output": "extend", "sortfield": "clock",
                                                       "sortorder": "DESC", "limit": limit})
            for value in reversed(history):
                ret[value["itemid"]]["values"].append([int(value["clock"]), value["value"]])
        return ret

    def get_triggers(self, host_name=None, description_contains=None, only_problems=False, min_severity=0,
                     limit=200):
        """
        Fetch triggers with expanded description and expression, and the template each one comes from.

        :param host_name: technical host name. None - all hosts.
        :param description_contains:
        :param only_problems: only the triggers in the problem state.
        :param min_severity: 0 - not classified ... 5 - disaster.
        :param limit:
        :return: trigger.get dicts, with "template" - the template the trigger is inherited from, if any.
        """

        self.login()
        params = {"output": ["triggerid", "description", "expression", "recovery_expression", "priority", "value",
                             "state", "status", "lastchange", "error", "templateid", "comments", "url"],
                  "expandDescription": True, "expandExpression": True, "selectHosts": ["host"],
                  "selectItems": ["itemid", "key_", "name"], "min_severity": min_severity,
                  "sortfield": "lastchange", "sortorder": "DESC", "limit": limit}
        if host_name:
            params["hostids"] = self.get_host_ids(host_name)
        if description_contains:
            params["search"] = {"description": description_contains}
        if only_problems:
            params["filter"] = {"value": 1}
        triggers = self.post("trigger.get", params=params)

        parent_ids = list({trigger["templateid"] for trigger in triggers if trigger.get("templateid") not in [None, "0"]})
        templates_by_trigger = {}
        if parent_ids:
            for parent in self.post("trigger.get", params={"triggerids": parent_ids, "output": ["triggerid"],
                                                           "selectHosts": ["host", "name"], "templated": True}):
                templates_by_trigger[parent["triggerid"]] = [host.get("name") or host.get("host")
                                                             for host in parent.get("hosts", [])]
        for trigger in triggers:
            trigger["templates"] = templates_by_trigger.get(trigger.get("templateid"), [])
        return triggers

    def init_graphs(self):
        """
        Fetch hosts.

        :return:
        """

        self.login()

        # todo: refactor to standard get
        ret = self.do_request("graph.get", params={
            "output": "extend",
            "sortfield": "name"
        })

        return ret["result"]


class ZabbixAPIObjectClass(object):
    """
    Base object class
    """

    def __init__(self, name, parent):
        self.name = name
        self.parent = parent

    def __getattr__(self, attr):
        """Dynamically create a method (ie: get)"""

        def fn(*args, **kwargs):
            if args and kwargs:
                raise TypeError("Found both args and kwargs")

            return self.parent.do_request(
                "{0}.{1}".format(self.name, attr), args or kwargs
            )["result"]

        return fn
