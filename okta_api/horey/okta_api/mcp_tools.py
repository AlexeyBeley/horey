"""
MCP tools of horey.okta_api. Loaded by horey.mcp, see mcp/README.md. Every tool is read-only: GET requests to the Okta
management API only.

The module level functions build the tool results. okta_api_actor.py prints the same results.
"""

from typing import TYPE_CHECKING, Any

from horey.okta_api.mcp_formatting import (check_limit, fit_to_size, list_result, summarize_app, summarize_app_detail,
                                           summarize_group, summarize_log_event, summarize_user, summarize_user_detail)
from horey.okta_api.okta_api import OktaAPI, OktaAPIError
from horey.okta_api.okta_api_configuration_policy import OktaAPIConfigurationPolicy
from horey.okta_api.time_utils import parse_time, utc_now

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

MAX_USERS_LIMIT = 500
MAX_USER_GROUPS_LIMIT = 1000
MAX_GROUPS_LIMIT = 1000
MAX_GROUP_MEMBERS_LIMIT = 1000
MAX_APPS_LIMIT = 500
MAX_APP_ASSIGNMENTS_LIMIT = 500
MAX_LOG_EVENTS_LIMIT = 1000
GROUP_TYPES = ("OKTA_GROUP", "APP_GROUP", "BUILT_IN")
USER_STATUSES = ("STAGED", "PROVISIONED", "ACTIVE", "RECOVERY", "LOCKED_OUT", "PASSWORD_EXPIRED", "SUSPENDED",
                 "DEPROVISIONED")


def check_choice(name: str, value: str, choices: tuple[str, ...]) -> str:
    """
    An optional enum argument. It goes into Okta search expressions: only the listed values are accepted.

    :param name: the argument name, for the error message.
    :param value: "" for none, case-insensitive.
    :param choices:
    :return: the value upper case, "" for none.
    """

    value = (value or "").strip().upper()
    if value and value not in choices:
        raise ValueError(f"{name} must be one of {list(choices)} or empty, got {value!r}")
    return value


def connection(api: OktaAPI) -> dict[str, Any]:
    """
    The check_connection tool result.

    :param api:
    :return:
    """

    return api.check_connection()


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def users_list(api: OktaAPI, query: str, search: str, status: str, limit: int) -> dict[str, Any]:
    """
    The list_users tool result.

    :return:
    """

    check_limit(limit, MAX_USERS_LIMIT)
    status = check_choice("status", status, USER_STATUSES)
    if query and (search or status):
        raise ValueError("query can not be combined with search or status: Okta does not combine q with search. "
                         "Use search with a name, e.g. profile.firstName sw \"Horey\"")
    expressions = [f"({search})" if search and status else search, f'status eq "{status}"' if status else ""]
    users = api.list_users(query=query or None, search=" and ".join(item for item in expressions if item) or None,
                           max_items=limit + 1)
    return list_result({"users": [summarize_user(user) for user in users[:limit]]}, "users", len(users) > limit)


def user_detail(api: OktaAPI, user: str) -> dict[str, Any]:
    """
    The get_user tool result.

    :return:
    """

    return {"user": summarize_user_detail(api.get_user(user))}


def user_groups(api: OktaAPI, user: str, limit: int) -> dict[str, Any]:
    """
    The list_user_groups tool result.

    :return:
    """

    check_limit(limit, MAX_USER_GROUPS_LIMIT)
    okta_user = api.get_user(user)
    groups = api.list_user_groups(str(okta_user.id), max_items=limit + 1)
    return list_result({"user": {"id": okta_user.id, "login": okta_user.login},
                        "groups": [summarize_group(group) for group in groups[:limit]]}, "groups", len(groups) > limit)


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def groups_list(api: OktaAPI, query: str, group_type: str, limit: int, search: str = "") -> dict[str, Any]:
    """
    The list_groups tool result. search (a raw Okta expression) is for the actor only.

    :return:
    """

    check_limit(limit, MAX_GROUPS_LIMIT)
    group_type = check_choice("group_type", group_type, GROUP_TYPES)
    if query and (group_type or search):
        raise ValueError("query (a group name prefix) can not be combined with group_type: Okta does not combine q "
                         "with search")
    expressions = [f"({search})" if search and group_type else search, f'type eq "{group_type}"' if group_type else ""]
    groups = api.list_groups(query=query or None, search=" and ".join(item for item in expressions if item) or None,
                             max_items=limit + 1)
    return list_result({"groups": [summarize_group(group) for group in groups[:limit]]}, "groups", len(groups) > limit)


def group_members(api: OktaAPI, group: str, status: str, limit: int) -> dict[str, Any]:
    """
    The list_group_members tool result.

    :return:
    """

    check_limit(limit, MAX_GROUP_MEMBERS_LIMIT)
    status = check_choice("status", status, USER_STATUSES)
    okta_group = api.resolve_group(group)
    members = api.list_group_users(str(okta_group.id), max_items=limit + 1, status=status or None)
    return list_result({"group": summarize_group(okta_group),
                        "members": [summarize_user(member) for member in members[:limit]]}, "members",
                       len(members) > limit)


def membership(api: OktaAPI, user: str, group: str) -> dict[str, Any]:
    """
    The check_user_in_group tool result.

    :return:
    """

    okta_user, okta_group, is_member = api.is_user_in_group(user, group)
    return {"user": {"id": okta_user.id, "login": okta_user.login, "status": okta_user.status},
            "group": {"id": okta_group.id, "name": okta_group.name, "type": okta_group.type}, "is_member": is_member}


def apps_list(api: OktaAPI, query: str, include_inactive: bool, limit: int) -> dict[str, Any]:
    """
    The list_apps tool result.

    :return:
    """

    check_limit(limit, MAX_APPS_LIMIT)
    apps = api.list_apps(query=query or None, include_inactive=include_inactive, max_items=limit + 1)
    return list_result({"apps": [summarize_app(app) for app in apps[:limit]]}, "apps", len(apps) > limit)


def app_detail(api: OktaAPI, app: str) -> dict[str, Any]:
    """
    The get_app tool result.

    :return:
    """

    return {"app": summarize_app_detail(api.resolve_app(app))}


def app_assignments(api: OktaAPI, app: str, limit: int) -> dict[str, Any]:
    """
    The list_app_assignments tool result: the assigned groups (names resolved with get_group, at most limit lookups)
    and the directly assigned users (scope USER).

    :return:
    """

    check_limit(limit, MAX_APP_ASSIGNMENTS_LIMIT)
    okta_app = api.resolve_app(app)
    group_assignments = api.list_app_group_assignments(str(okta_app.id), max_items=limit + 1)
    groups = []
    for assignment in group_assignments[:limit]:
        try:
            groups.append(summarize_group(api.get_group(str(assignment.get("id")))))
        except OktaAPIError as error_inst:
            if error_inst.status_code != 404:
                raise
            groups.append({"id": assignment.get("id")})

    users = api.list_app_user_assignments(str(okta_app.id), max_items=limit + 1, scope="USER")
    result: dict[str, Any] = {
        "app": {"id": okta_app.id, "label": okta_app.label}, "groups": groups,
        "users": [{key: value for key, value in (("id", user.get("id")), ("user_name", user.get("user_name")),
                                                 ("status", user.get("status"))) if value is not None}
                  for user in users[:limit]]}
    if len(group_assignments) > limit or len(users) > limit:
        result["truncated"] = True
    return fit_to_size(fit_to_size(result, "users"), "groups")


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def system_log(api: OktaAPI, since: str, until: str, filter_expression: str, query: str, limit: int) -> dict[str, Any]:
    """
    The search_system_log tool result.

    :return:
    """

    check_limit(limit, MAX_LOG_EVENTS_LIMIT)
    now = utc_now()
    start, end = parse_time(since, now), parse_time(until, now)
    if start >= end:
        raise ValueError(f"since {start.isoformat()} must be before until {end.isoformat()}")
    events = api.list_log_events(start, end, filter_expression=filter_expression or None, query=query or None,
                                 max_items=limit + 1)
    return list_result({"since": start.isoformat(), "until": end.isoformat(),
                        "events": [summarize_log_event(event) for event in events[:limit]]}, "events",
                       len(events) > limit)


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def okta_api(configuration_name: str | None) -> OktaAPI:
        return OktaAPI(registry.get_configuration(OktaAPIConfigurationPolicy, configuration_name))

    # The tool parameters are the MCP input schema.
    @registry.tool(read_only=True)
    def check_connection(configuration_name: str | None = None) -> dict[str, Any]:
        """
        Check the Okta connection: one GET of the groups endpoint with the configured credentials.
        Returns org_url, auth_mode ("api_token" or "service_app"), ok=true, and scopes (the granted OAuth scopes,
        service_app mode only). Okta errors say what to fix: credentials, admin role or scopes.
        """
        return connection(okta_api(configuration_name))

    @registry.tool(read_only=True)
    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def list_users(query: str = "", search: str = "", status: str = "", limit: int = 50,
                   configuration_name: str | None = None) -> dict[str, Any]:
        """
        List Okta users. query: prefix match on first name, last name or email (Okta "q"). search: an Okta search
        expression, e.g. profile.department eq "Engineering" or profile.email sw "user-horey". status: STAGED,
        PROVISIONED, ACTIVE, RECOVERY, LOCKED_OUT, PASSWORD_EXPIRED, SUSPENDED or DEPROVISIONED, AND-combined with
        search. query can not be combined with search or status. limit: 1-500.
        Returns users [{id, login, email, name, status, title, department, last_login}], count, and truncated=true
        when more users matched.
        """
        return users_list(okta_api(configuration_name), query, search, status, limit)

    @registry.tool(read_only=True)
    def get_user(user: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get one Okta user by id (00u...) or login (e.g. user-horey@horey.com).
        Returns user {id, login, email, name, status, title, department, last_login, created, activated,
        status_changed, last_updated, password_changed}.
        """
        return user_detail(okta_api(configuration_name), user)

    @registry.tool(read_only=True)
    def list_user_groups(user: str, limit: int = 200, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the groups of an Okta user: user is an id (00u...) or a login. limit: 1-1000.
        Returns user {id, login}, groups [{id, name, type, description}], count, and truncated=true when the user has
        more groups.
        """
        return user_groups(okta_api(configuration_name), user, limit)

    @registry.tool(read_only=True)
    def list_groups(query: str = "", group_type: str = "", limit: int = 100,
                    configuration_name: str | None = None) -> dict[str, Any]:
        """
        List Okta groups. query: group name prefix. group_type: OKTA_GROUP, APP_GROUP or BUILT_IN; not with query.
        limit: 1-1000.
        Returns groups [{id, name, type, description}], count, and truncated=true when more groups matched.
        """
        return groups_list(okta_api(configuration_name), query, group_type, limit)

    @registry.tool(read_only=True)
    def list_group_members(group: str, status: str = "", limit: int = 200,
                           configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the members of an Okta group: group is an id (00g...) or the exact, case-sensitive name. status filters
        the members (e.g. ACTIVE, SUSPENDED, DEPROVISIONED). limit: 1-1000.
        Returns group {id, name, type, description}, members [{id, login, email, name, status, title, department,
        last_login}], count, and truncated=true when there are more members.
        To check one user, use okta_api_check_user_in_group: it is much cheaper for big groups.
        """
        return group_members(okta_api(configuration_name), group, status, limit)

    @registry.tool(read_only=True)
    def check_user_in_group(user: str, group: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Check whether an Okta user is a member of a group. user: id (00u...) or login. group: id (00g...) or exact
        name. Fails when several groups have the name: pass the id.
        Returns user {id, login, status}, group {id, name, type} and is_member (true / false).
        """
        return membership(okta_api(configuration_name), user, group)

    @registry.tool(read_only=True)
    def list_apps(query: str = "", include_inactive: bool = False, limit: int = 100,
                  configuration_name: str | None = None) -> dict[str, Any]:
        """
        List Okta applications. query: name or label prefix. include_inactive: also the INACTIVE apps (default ACTIVE
        only). limit: 1-500.
        Returns apps [{id, label, name, status, sign_on_mode}], count, and truncated=true when more apps matched.
        """
        return apps_list(okta_api(configuration_name), query, include_inactive, limit)

    @registry.tool(read_only=True)
    def get_app(app: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get one Okta application: app is an id (0oa...) or the exact label or name (case-insensitive).
        Returns app {id, label, name, status, sign_on_mode, client_id, token_endpoint_auth_method, oauth_client
        {redirect_uris, post_logout_redirect_uris, grant_types, response_types, application_type, pkce_required,
        initiate_login_uri}}. Never client secrets or keys.
        """
        return app_detail(okta_api(configuration_name), app)

    @registry.tool(read_only=True)
    def list_app_assignments(app: str, limit: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List who is assigned to an Okta application: app is an id (0oa...) or the exact label or name. limit: 1-500,
        applied to the groups and to the users separately.
        Returns app {id, label}, groups [{id, name, type, description}] (the assigned groups), users [{id, user_name,
        status}] (the users assigned directly, not through a group), and truncated=true when there are more.
        """
        return app_assignments(okta_api(configuration_name), app, limit)

    @registry.tool(read_only=True)
    # pylint: disable-next=too-many-arguments,too-many-positional-arguments,redefined-builtin
    def search_system_log(since: str = "24h", until: str = "", filter: str = "", query: str = "", limit: int = 100,
                          configuration_name: str | None = None) -> dict[str, Any]:
        """
        Search the Okta System Log, newest first. since, until: durations before now ("15m", "2h", "7d") or ISO 8601
        (UTC without an offset); until "" is now. Okta keeps 90 days. filter: an Okta System Log filter expression,
        e.g. eventType eq "user.session.start", or outcome.result eq "FAILURE" and actor.alternateId eq
        "user-horey@horey.com". query: keywords matched anywhere in the event. limit: 1-1000.
        Returns since, until, events [{published, event_type, severity, outcome, reason, message, actor {type,
        alternate_id, display_name}, client_ip, targets [{type, alternate_id, display_name}] (the first 5)}], count,
        and truncated=true when more events matched.
        """
        return system_log(okta_api(configuration_name), since, until, filter, query, limit)
