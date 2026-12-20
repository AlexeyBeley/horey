"""
Command line of horey.okta_api. Read-only: every action prints compact JSON built with the MCP tool result functions,
with the same redaction.

Usage:
    python okta_api_actor.py --action list_groups --configuration_file_path okta_api_configuration.json --query group-horey

"""

import argparse
import json
from collections.abc import Callable
from typing import Any

from horey.common_utils.actions_manager import ActionsManager
from horey.okta_api import mcp_tools
from horey.okta_api.okta_api import OktaAPI
from horey.okta_api.okta_api_configuration_policy import OktaAPIConfigurationPolicy

action_manager = ActionsManager()

TRUE_VALUES = ("true", "yes", "1")
FALSE_VALUES = ("false", "no", "0")


def str_to_bool(value: str) -> bool:
    """
    "true" / "false" command line values.

    :param value:
    :return:
    """

    if value.strip().lower() in TRUE_VALUES:
        return True
    if value.strip().lower() in FALSE_VALUES:
        return False
    raise argparse.ArgumentTypeError(f"true or false expected, received: {value!r}")


def build_parser(description: str, arguments: tuple[tuple[str, dict[str, Any]], ...] = ()) -> argparse.ArgumentParser:
    """
    A parser with --configuration_file_path and the action arguments.

    :param description:
    :param arguments: (name, argparse.add_argument keyword arguments)
    :return:
    """

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--configuration_file_path", type=str, required=True,
                        help="OktaAPIConfigurationPolicy .py or .json file")
    for name, kwargs in arguments:
        parser.add_argument(f"--{name}", **kwargs)
    return parser


def get_okta_api(arguments: argparse.Namespace) -> OktaAPI:
    """
    OktaAPI from --configuration_file_path.

    :param arguments:
    :return:
    """

    configuration = OktaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = arguments.configuration_file_path
    configuration.init_from_file()
    return OktaAPI(configuration)


def print_json(result: dict[str, Any]) -> dict[str, Any]:
    """
    Print a result as one JSON line.

    :param result:
    :return: result
    """

    print(json.dumps(result, default=str))
    return result


def register(name: str, description: str, arguments: tuple[tuple[str, dict[str, Any]], ...],
             build_result: Callable[[OktaAPI, argparse.Namespace], dict[str, Any]]) -> None:
    """
    Register an action printing build_result(api, arguments).

    :param name: the --action value.
    :param description:
    :param arguments: the action arguments, besides --configuration_file_path.
    :param build_result:
    :return:
    """

    def action(parsed: argparse.Namespace) -> dict[str, Any]:
        return print_json(build_result(get_okta_api(parsed), parsed))

    action_manager.register_action(name, lambda: build_parser(description, arguments), action)


REQUIRED_USER = ("user", {"type": str, "required": True, "help": "Okta user id or login"})
REQUIRED_GROUP = ("group", {"type": str, "required": True, "help": "Okta group id or exact name"})
REQUIRED_APP = ("app", {"type": str, "required": True, "help": "Okta app id or exact label / name"})
QUERY = ("query", {"type": str, "default": ""})
SEARCH = ("search", {"type": str, "default": "", "help": "Okta search expression"})

register("check_connection", "Check the Okta connection", (),
         lambda api, arguments: mcp_tools.connection(api))
register("list_users", "List users", (QUERY, SEARCH, ("limit", {"type": int, "default": 50})),
         lambda api, arguments: mcp_tools.users_list(api, arguments.query, arguments.search, "", arguments.limit))
register("get_user", "Get a user", (REQUIRED_USER,),
         lambda api, arguments: mcp_tools.user_detail(api, arguments.user))
register("user_groups", "List the groups of a user", (REQUIRED_USER,),
         lambda api, arguments: mcp_tools.user_groups(api, arguments.user, mcp_tools.MAX_USER_GROUPS_LIMIT))
register("list_groups", "List groups", (QUERY, SEARCH, ("limit", {"type": int, "default": 100})),
         lambda api, arguments: mcp_tools.groups_list(api, arguments.query, "", arguments.limit,
                                                      search=arguments.search))
register("group_members", "List the members of a group", (REQUIRED_GROUP,),
         lambda api, arguments: mcp_tools.group_members(api, arguments.group, "",
                                                        mcp_tools.MAX_GROUP_MEMBERS_LIMIT))
register("check_membership", "Check whether a user is a member of a group", (REQUIRED_USER, REQUIRED_GROUP),
         lambda api, arguments: mcp_tools.membership(api, arguments.user, arguments.group))
register("list_apps", "List applications",
         (QUERY, ("include_inactive", {"type": str_to_bool, "default": False, "help": "true or false"})),
         lambda api, arguments: mcp_tools.apps_list(api, arguments.query, arguments.include_inactive,
                                                    mcp_tools.MAX_APPS_LIMIT))
register("app_assignments", "List the groups and users assigned to an application", (REQUIRED_APP,),
         lambda api, arguments: mcp_tools.app_assignments(api, arguments.app, mcp_tools.MAX_APP_ASSIGNMENTS_LIMIT))
register("logs", "Search the System Log",
         (("since", {"type": str, "default": "24h"}), ("until", {"type": str, "default": ""}),
          ("filter", {"type": str, "default": "", "help": "Okta System Log filter expression"}),
          ("limit", {"type": int, "default": 100})),
         lambda api, arguments: mcp_tools.system_log(api, arguments.since, arguments.until, arguments.filter, "",
                                                     arguments.limit))

if __name__ == "__main__":
    action_manager.call_action()
