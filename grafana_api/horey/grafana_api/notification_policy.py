"""
Notification policy tree: normalized from the RoutingTree resource (notifications.alerting.grafana.app) or from the
provisioning API (/api/v1/provisioning/policies), and Alertmanager routing: the routes an alert with given labels is
delivered through.
"""

import re
from typing import Any

# Alertmanager's defaults, also Grafana's.
DEFAULT_TIMINGS = {"group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h"}
TIMING_KEYS = ("group_wait", "group_interval", "repeat_interval")
MATCHER_TYPES = ("=", "!=", "=~", "!~")
# A string matcher of the provisioning API: label="value", label=~"regex", quotes optional.
MATCHER_REGEX = re.compile(r'^\s*([^=!~\s]+)\s*(=~|!~|!=|=)\s*(?:"((?:[^"\\]|\\.)*)"|(.*?))\s*$')
ROOT_DESCRIPTION = "(default policy)"


class NotificationPolicyTree:
    """
    A normalized route is {"receiver", "matchers": [{"label", "type", "value"}], "group_by", "group_wait",
    "group_interval", "repeat_interval", "continue", "mute_time_intervals", "active_time_intervals", "routes"}: missing
    values are None or empty, the root route has no matchers.
    """

    @staticmethod
    def from_routing_tree(spec: dict[str, Any]) -> dict[str, Any]:
        """
        RoutingTree spec: {"defaults": {receiver, group_by, timings}, "routes": [...]}.

        :param spec:
        :return: the root route
        """

        defaults = spec.get("defaults") if isinstance(spec.get("defaults"), dict) else {}
        root = NotificationPolicyTree.normalize_route({**defaults, "routes": spec.get("routes") or []})
        root.update({"matchers": [], "continue": False})
        return root

    @staticmethod
    def from_provisioning_route(route: dict[str, Any]) -> dict[str, Any]:
        """
        Provisioning API Route: receiver, group_by, object_matchers [[label, type, value]], matchers ["label=value"],
        continue, timings, mute and active time intervals, routes.

        :param route:
        :return: the root route
        """

        root = NotificationPolicyTree.normalize_route(route if isinstance(route, dict) else {})
        root.update({"matchers": [], "continue": False})
        return root

    @staticmethod
    def normalize_route(route: dict[str, Any]) -> dict[str, Any]:
        """
        One route and its children, from either format.

        :param route:
        :return:
        """

        return {"receiver": route.get("receiver") or None,
                "matchers": NotificationPolicyTree.normalize_matchers(route),
                "group_by": [str(label) for label in route["group_by"]] if isinstance(route.get("group_by"), list) else None,
                **{key: route.get(key) or None for key in TIMING_KEYS},
                "continue": bool(route.get("continue")),
                "mute_time_intervals": [str(name) for name in route.get("mute_time_intervals") or []],
                "active_time_intervals": [str(name) for name in route.get("active_time_intervals") or []],
                "routes": [NotificationPolicyTree.normalize_route(child) for child in route.get("routes") or []
                           if isinstance(child, dict)]}

    @staticmethod
    def normalize_matchers(route: dict[str, Any]) -> list[dict[str, str]]:
        """
        The matchers of a route in any of the forms: {"label", "type", "value"} objects, "label=value" strings,
        [label, type, value] object matchers, legacy match / match_re maps.

        :param route:
        :return:
        """

        matchers = []
        for matcher in route.get("matchers") or []:
            if isinstance(matcher, dict) and matcher.get("label"):
                matchers.append({"label": str(matcher["label"]), "type": str(matcher.get("type") or "="),
                                 "value": str(matcher.get("value") or "")})
            elif isinstance(matcher, str) and NotificationPolicyTree.parse_matcher(matcher) is not None:
                matchers.append(NotificationPolicyTree.parse_matcher(matcher) or {})
        for matcher in route.get("object_matchers") or []:
            if isinstance(matcher, (list, tuple)) and len(matcher) == 3:
                matchers.append({"label": str(matcher[0]), "type": str(matcher[1]), "value": str(matcher[2])})
        for key, matcher_type in [("match", "="), ("match_re", "=~")]:
            for label, value in (route.get(key) or {}).items():
                matchers.append({"label": str(label), "type": matcher_type, "value": str(value)})
        return matchers

    @staticmethod
    def parse_matcher(text: str) -> dict[str, str] | None:
        """
        A string matcher: label=value, label!=value, label=~regex, label!~regex, the value optionally quoted.

        :param text:
        :return: None if it does not parse
        """

        match = MATCHER_REGEX.match(text)
        if match is None:
            return None
        value = match.group(3) if match.group(3) is not None else match.group(4)
        return {"label": match.group(1), "type": match.group(2), "value": re.sub(r"\\(.)", r"\1", value)}

    @staticmethod
    def matcher_text(matcher: dict[str, str]) -> str:
        """
        label<type>value, e.g. team=horey.

        :param matcher:
        :return:
        """

        return f"{matcher['label']}{matcher['type']}{matcher['value']}"

    @staticmethod
    def matcher_matches(matcher: dict[str, str], labels: dict[str, str]) -> bool:
        """
        Alertmanager matching: a missing label is "", regexes are anchored at both ends.

        :param matcher:
        :param labels:
        :return:
        """

        value, expected, matcher_type = str(labels.get(matcher["label"], "")), matcher["value"], matcher["type"]
        if matcher_type == "=":
            return value == expected
        if matcher_type == "!=":
            return value != expected
        try:
            matched = re.fullmatch(expected, value) is not None
        except re.error:
            return False
        return matched if matcher_type == "=~" else not matched

    @classmethod
    def match(cls, root: dict[str, Any], labels: dict[str, str]) -> list[dict[str, Any]]:
        """
        The routes an alert with these labels is delivered through, as Alertmanager routes it: depth first, the first
        matching child wins unless it has continue: true, a route without a matching child is the match itself.
        Receiver, group_by and the timings are inherited from the parent when not set; mute and active time intervals
        apply to the route that sets them.

        :param root:
        :param labels:
        :return: [{"path": [route descriptions from the root], "receiver", "group_by", timings, "continue",
            "mute_time_intervals", "active_time_intervals"}]
        """

        return cls._match(root, labels, {"receiver": None, "group_by": None, **DEFAULT_TIMINGS}, [])

    @classmethod
    def _match(cls, route: dict[str, Any], labels: dict[str, str], inherited: dict[str, Any],
               path: list[str]) -> list[dict[str, Any]]:
        """
        Match one route and its children.

        :param route:
        :param labels:
        :param inherited: the parent's effective settings
        :param path:
        :return:
        """

        if not all(cls.matcher_matches(matcher, labels) for matcher in route["matchers"]):
            return []
        effective = {"receiver": route["receiver"] or inherited["receiver"],
                     "group_by": route["group_by"] if route["group_by"] is not None else inherited["group_by"],
                     **{key: route[key] or inherited[key] for key in TIMING_KEYS}}
        path = path + [cls.describe(route) if path else ROOT_DESCRIPTION]
        matches: list[dict[str, Any]] = []
        for child in route["routes"]:
            child_matches = cls._match(child, labels, effective, path)
            matches += child_matches
            if child_matches and not child["continue"]:
                break
        if matches:
            return matches
        return [{"path": path, **effective, "continue": route["continue"],
                 "mute_time_intervals": route["mute_time_intervals"], "active_time_intervals": route["active_time_intervals"]}]

    @classmethod
    def describe(cls, route: dict[str, Any]) -> str:
        """
        A route by its matchers.

        :param route:
        :return:
        """

        return ", ".join(cls.matcher_text(matcher) for matcher in route["matchers"]) or "(no matchers)"

    @classmethod
    def time_interval_names(cls, route: dict[str, Any]) -> set[str]:
        """
        The mute and active time intervals the tree references.

        :param route:
        :return:
        """

        names = set(route["mute_time_intervals"]) | set(route["active_time_intervals"])
        for child in route["routes"]:
            names |= cls.time_interval_names(child)
        return names

    @classmethod
    def to_compact(cls, route: dict[str, Any], budget: list[int]) -> dict[str, Any]:
        """
        The tree without empty fields, matchers as "label=value" strings. At most budget[0] routes are rendered.

        :param route:
        :param budget: [the number of routes left], decremented; at 0 the children are cut and "routes_truncated" set.
        :return:
        """

        budget[0] -= 1
        ret: dict[str, Any] = {key: route[key] for key in ["receiver", "group_by", *TIMING_KEYS] if route[key] is not None}
        if route["matchers"]:
            ret["matchers"] = [cls.matcher_text(matcher) for matcher in route["matchers"]]
        if route["continue"]:
            ret["continue"] = True
        for key in ["mute_time_intervals", "active_time_intervals"]:
            if route[key]:
                ret[key] = route[key]
        children = []
        for child in route["routes"]:
            if budget[0] <= 0:
                ret["routes_truncated"] = True
                break
            children.append(cls.to_compact(child, budget))
        if children:
            ret["routes"] = children
        return ret
