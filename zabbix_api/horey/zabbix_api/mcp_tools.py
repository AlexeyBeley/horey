"""
MCP tools of horey.zabbix_api. Loaded by horey.mcp, see mcp/README.md.
"""

import time
from typing import TYPE_CHECKING, Any

from horey.zabbix_api.zabbix_api import ZabbixAPI
from horey.zabbix_api.zabbix_api_configuration_policy import ZabbixAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

SEVERITIES = ["not_classified", "information", "warning", "average", "high", "disaster"]
VALUE_TYPES = {"0": "float", "1": "character", "2": "log", "3": "unsigned", "4": "text", "5": "binary"}
NUMERIC_VALUE_TYPES = ["0", "3"]


def summarize_history(item: dict[str, Any], values: list[list[Any]], max_points: int) -> dict[str, Any]:
    """
    One item's history: min/max/avg over all the values (numeric items) and the newest max_points values.

    :param item: item.get dict.
    :param values: [[clock, value], ...] oldest first.
    :param max_points:
    :return:
    """

    ret = {"itemid": item.get("itemid"), "name": item.get("name"), "key": item.get("key_"),
           "units": item.get("units"), "hosts": [host.get("host") for host in item.get("hosts", [])],
           "count": len(values)}
    if item.get("value_type") in NUMERIC_VALUE_TYPES and values:
        numbers = [float(value) for _, value in values]
        ret.update({"min": min(numbers), "max": max(numbers), "avg": sum(numbers) / len(numbers),
                    "min_clock": values[numbers.index(min(numbers))][0],
                    "max_clock": values[numbers.index(max(numbers))][0]})
    ret["truncated"] = len(values) > max_points
    ret["values"] = values[-max_points:] if max_points else []
    return ret


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def zabbix_api(configuration_name: str | None) -> ZabbixAPI:
        return ZabbixAPI(registry.get_configuration(ZabbixAPIConfigurationPolicy, configuration_name))

    @registry.tool(read_only=True)
    def get_api_version(configuration_name: str | None = None) -> str:
        """Get the Zabbix server API version."""
        return zabbix_api(configuration_name).api_version()

    @registry.tool(read_only=True)
    def list_hosts(name_contains: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Zabbix hosts: host, name, status (0 - enabled, 1 - disabled), groups, templates, interface IPs."""
        ret = []
        for host in zabbix_api(configuration_name).init_hosts():
            if name_contains not in (host.host or ""):
                continue
            ret.append({"hostid": host.hostid, "host": host.host, "name": host.name, "status": host.status,
                        "groups": [group.get("name") for group in host.hostgroups or []],
                        "templates": [template.get("name") for template in host.parent_templates or []],
                        "interfaces": [interface.get("ip") or interface.get("dns") for interface in host.interfaces or []]})
        return ret

    @registry.tool(read_only=True)
    def list_templates(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Zabbix templates: templateid, host (technical name), name."""
        return [{"templateid": template.get("templateid"), "host": template.get("host"), "name": template.get("name")}
                for template in zabbix_api(configuration_name).init_templates()]

    @registry.tool(read_only=True)
    def list_problems(min_severity: int = 0, limit: int = 100,
                      configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the current (unresolved) Zabbix problems, newest first: name, severity, acknowledged, start time (unix),
        hosts. min_severity: 0 - not classified, 1 - information, 2 - warning, 3 - average, 4 - high, 5 - disaster.
        """
        api = zabbix_api(configuration_name)
        api.login()
        problems = api.post("problem.get", params={"recent": False, "severities": list(range(min_severity, 6)),
                                                   "sortfield": ["eventid"], "sortorder": "DESC", "limit": limit})
        trigger_ids = [problem["objectid"] for problem in problems]
        hosts_by_trigger = {}
        if trigger_ids:
            for trigger in api.post("trigger.get", params={"triggerids": trigger_ids, "selectHosts": ["host"],
                                                           "output": ["triggerid"]}):
                hosts_by_trigger[trigger["triggerid"]] = [host["host"] for host in trigger.get("hosts", [])]
        return [{"eventid": problem.get("eventid"), "name": problem.get("name"),
                 "severity": SEVERITIES[int(problem.get("severity", 0))], "acknowledged": problem.get("acknowledged") == "1",
                 "clock": problem.get("clock"), "hosts": hosts_by_trigger.get(problem["objectid"], [])}
                for problem in problems]

    @registry.tool(read_only=True)
    def list_items(host: str = "", key_contains: str = "", name_contains: str = "", limit: int = 200,
                   configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Zabbix items (metrics) with their last values: itemid, name, key, value type, units, last value,
        last clock (unix), state (0 - normal, 1 - not supported), error. host: technical host name (exact),
        empty - all hosts. key_contains / name_contains: substring filters, e.g. key_contains="nvme0n1".
        Use the itemid with get_history.
        """
        items = zabbix_api(configuration_name).get_items(host_name=host or None, key_contains=key_contains or None,
                                                         name_contains=name_contains or None, limit=limit)
        return [{"itemid": item.get("itemid"), "name": item.get("name"), "key": item.get("key_"),
                 "hosts": [item_host.get("host") for item_host in item.get("hosts", [])],
                 "value_type": VALUE_TYPES.get(item.get("value_type"), item.get("value_type")),
                 "units": item.get("units"), "lastvalue": item.get("lastvalue"), "prevvalue": item.get("prevvalue"),
                 "lastclock": item.get("lastclock"), "delay": item.get("delay"), "state": item.get("state"),
                 "enabled": item.get("status") == "0", "error": item.get("error") or None} for item in items]

    @registry.tool(read_only=True)
    def get_history(item_ids: list[str], time_from: int | None = None, time_till: int | None = None,
                    hours_back: float = 1.0, max_points: int = 200,
                    configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get the history (values over time) of Zabbix items, e.g. disk read/write await. Per item: count, min, max,
        avg (numeric items, with the unix clock of min and max) and the newest max_points [clock, value] pairs,
        oldest first. time_from / time_till: unix seconds. Default: the last hours_back hours.
        History is kept for a limited time (often 7-30 days), older periods return no values.
        """
        time_till = int(time_till if time_till is not None else time.time())
        time_from = int(time_from if time_from is not None else time_till - hours_back * 3600)
        history = zabbix_api(configuration_name).get_history(item_ids, time_from, time_till, limit=10000)
        return [summarize_history(data["item"], data["values"], max_points) for data in history.values()]

    @registry.tool(read_only=True)
    def list_triggers(host: str = "", description_contains: str = "", only_problems: bool = False,
                      min_severity: int = 0, limit: int = 200,
                      configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Zabbix triggers: description, expanded expression, severity, value (ok/problem), last change (unix),
        enabled, the items it uses and the templates it is inherited from. host: technical host name (exact),
        empty - all hosts. only_problems: only the triggers currently in the problem state.
        min_severity: 0 - not classified ... 5 - disaster.
        """
        triggers = zabbix_api(configuration_name).get_triggers(
            host_name=host or None, description_contains=description_contains or None,
            only_problems=only_problems, min_severity=min_severity, limit=limit)
        return [{"triggerid": trigger.get("triggerid"), "description": trigger.get("description"),
                 "expression": trigger.get("expression"), "recovery_expression": trigger.get("recovery_expression") or None,
                 "severity": SEVERITIES[int(trigger.get("priority", 0))],
                 "value": "problem" if trigger.get("value") == "1" else "ok",
                 "lastchange": trigger.get("lastchange"), "enabled": trigger.get("status") == "0",
                 "error": trigger.get("error") or None,
                 "hosts": [trigger_host.get("host") for trigger_host in trigger.get("hosts", [])],
                 "items": [{"itemid": item.get("itemid"), "key": item.get("key_")} for item in trigger.get("items", [])],
                 "templates": trigger.get("templates", [])} for trigger in triggers]
