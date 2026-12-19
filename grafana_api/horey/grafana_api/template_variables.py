"""
Dashboard template variables: their values (current, overrides, $__all resolved) and the interpolation of queries,
formatted for the target data source and field as Grafana does.
"""

import copy
import dataclasses
import json
import re
from typing import Any, Callable
from urllib.parse import quote

ALL_VALUE = "$__all"
ALL_TEXT = "All"
# Grafana's variable syntax: $var, [[var]], [[var:format]], ${var}, ${var.fieldPath}, ${var:format}.
VARIABLE_REGEX = re.compile(r"\$(\w+)|\[\[(\w+?)(?::(\w+))?\]\]|\$\{(\w+)(?:\.([^:^}]+))?(?::([^}]+))?\}")
# A field that is exactly one variable reference.
REFERENCE_REGEX = re.compile(r"^(?:\$(\w+)|\[\[(\w+)\]\]|\$\{(\w+)\})$")
FORMATS = ("csv", "pipe", "regex", "singlequote", "doublequote", "sqlstring", "json", "raw", "text", "queryparam")
SQL_DATASOURCE_TYPES = ("mysql", "postgres", "mssql", "grafana-postgresql-datasource", "grafana-mysql-datasource",
                        "grafana-mssql-datasource")
REGEX_SPECIAL_CHARACTERS = re.compile(r"[\\^$*+?.()|\[\]{}/]")
PROMETHEUS_REGEX_SPECIAL_CHARACTERS = re.compile(r"[$^*{}\[\]'+?.()|]")
CUSTOM_OPTION_REGEX = re.compile(r"(?:\\,|[^,])+")
CUSTOM_TEXT_VALUE_REGEX = re.compile(r"^\s*(.+)\s:\s(.+)$")


def datasource_kind(datasource_type: str | None) -> str:
    """
    The interpolation family of a data source type.

    :param datasource_type: e.g. "influxdb", "cloudwatch", "grafana-postgresql-datasource"
    :return: "sql", "influxdb", "prometheus" (Prometheus and Loki), "cloudwatch" or "glob" (Grafana's default format,
        the other types)
    """

    datasource_type = (datasource_type or "").lower()
    if datasource_type in SQL_DATASOURCE_TYPES or "sql" in datasource_type:
        return "sql"
    if datasource_type == "influxdb":
        return "influxdb"
    if datasource_type in ("prometheus", "loki"):
        return "prometheus"
    if datasource_type == "cloudwatch":
        return "cloudwatch"
    return "glob"


def regex_escape(value: str) -> str:
    r"""
    Grafana's regex escaping (kbn.regexEscape): a backslash before \ ^ $ * + ? . ( ) | [ ] { } /.

    :param value:
    :return:
    """

    return REGEX_SPECIAL_CHARACTERS.sub(lambda match: "\\" + match.group(0), value)


def prometheus_regex_escape(value: str) -> str:
    """
    A regex inside a PromQL / LogQL string literal: the escapes are escaped again, as Grafana's Prometheus data source
    does. "a.b" -> "a\\\\.b".

    :param value:
    :return:
    """

    return PROMETHEUS_REGEX_SPECIAL_CHARACTERS.sub(lambda match: "\\\\" + match.group(0), value.replace("\\", "\\\\\\\\"))


def sql_quote(value: str) -> str:
    """
    SQL string literal: single quotes doubled.

    :param value:
    :return:
    """

    return "'" + value.replace("'", "''") + "'"


def parse_custom_query(query: Any) -> list[dict[str, str]]:
    """
    A custom variable's options: comma separated ("\\," escapes a comma), each "value" or "text : value".

    :param query:
    :return: [{"text": ..., "value": ...}]
    """

    options = []
    for item in CUSTOM_OPTION_REGEX.findall(query if isinstance(query, str) else ""):
        item = item.replace("\\,", ",")
        match = CUSTOM_TEXT_VALUE_REGEX.match(item)
        text, value = (match.group(1), match.group(2)) if match else (item, item)
        if value.strip():
            options.append({"text": text.strip(), "value": value.strip()})
    return options


@dataclasses.dataclass
class ResolvedVariable:
    """
    A variable's value: a string or a list (multi value), its text, whether a single value is formatted as one of a
    multi value (multi or include all variables), and the custom all value, inserted unformatted.
    """

    value: str | list[str]
    text: str
    multi: bool
    all_value: str | None = None

    @property
    def values(self) -> list[str]:
        """
        The values as a list.

        :return:
        """

        if self.all_value is not None:
            return [self.all_value]
        return list(self.value) if isinstance(self.value, list) else [self.value]


VariableResolver = Callable[[dict[str, Any], "TemplateVariables"], list[dict[str, str]]]


class TemplateVariables:
    """
    The template variables of a dashboard with the caller's overrides. Values are resolved lazily, when a query uses
    them: $__all takes the variable's allValue, a custom variable's options, or the resolver's options (query
    variables: the same mechanism as GrafanaAPI.get_variable_options). A value that can not be resolved raises
    ValueError: a query is never built from an unresolved value.
    """

    def __init__(self, dashboard: dict[str, Any] | None = None, overrides: dict[str, Any] | None = None,
                 resolver: VariableResolver | None = None, max_all_values: int = 500) -> None:
        self.models: dict[str, dict[str, Any]] = {
            variable["name"]: variable for variable in ((dashboard or {}).get("templating") or {}).get("list") or []
            if isinstance(variable, dict) and isinstance(variable.get("name"), str) and variable["name"]}
        self.overrides: dict[str, Any] = dict(overrides or {})
        self.resolver = resolver
        self.max_all_values = max_all_values
        self.cache: dict[str, ResolvedVariable] = {}
        self.resolving: set[str] = set()
        # The values actually used by the interpolations: name -> value.
        self.used: dict[str, Any] = {}
        self.warnings: list[str] = []

    def has(self, name: str) -> bool:
        """
        A dashboard variable or an override.

        :param name:
        :return:
        """

        return name in self.overrides or name in self.models

    @staticmethod
    def is_all(value: Any) -> bool:
        """
        "$__all", alone or in a list.

        :param value:
        :return:
        """

        return value == ALL_VALUE or (isinstance(value, (list, tuple)) and ALL_VALUE in value)

    def values(self) -> dict[str, Any]:
        """
        Every variable resolved: name -> value (a string, a list, or the custom all value).

        :return:
        """

        ret = {}
        for name in list(self.models) + [name for name in self.overrides if name not in self.models]:
            resolved = self.resolve(name)
            ret[name] = resolved.value if resolved.all_value is None else resolved.all_value
        return ret

    def resolve(self, name: str) -> ResolvedVariable:
        """
        The variable's value, resolved once.

        :param name:
        :return:
        """

        if name in self.cache:
            return self.cache[name]
        if name in self.resolving:
            raise ValueError(f"Variable {name} depends on itself (resolving {sorted(self.resolving)}): pass "
                             f"variables={{'{name}': ...}}")
        self.resolving.add(name)
        try:
            resolved = self._resolve(name)
        finally:
            self.resolving.discard(name)
        self.cache[name] = resolved
        return resolved

    def _resolve(self, name: str) -> ResolvedVariable:
        """
        Override or current value, $__all resolved.

        :param name:
        :return:
        """

        model = self.models.get(name) or {}
        multi = bool(model.get("multi") or model.get("includeAll"))
        if name in self.overrides:
            value, text = self.overrides[name], None
        else:
            current = model.get("current") or {}
            value, text = current.get("value"), current.get("text")
        if self.is_all(value):
            return self._resolve_all(name, model)
        if isinstance(value, (list, tuple)):
            values = [self._string(item) for item in value]
            if not values:
                raise ValueError(f"Variable {name} has no value: pass variables={{'{name}': [...]}}, see get_variable_options")
            return ResolvedVariable(values, self._text(text, values), True)
        value = "" if value is None else self._string(value)
        return ResolvedVariable(value, self._text(text, [value]), multi)

    def _resolve_all(self, name: str, model: dict[str, Any]) -> ResolvedVariable:
        """
        $__all: the custom all value; a custom variable's options; the saved options of a variable that is never
        refreshed (refresh 0); else the resolver's options (the saved options when there is no resolver).

        :param name:
        :param model:
        :return:
        """

        all_value = model.get("allValue")
        if isinstance(all_value, str) and all_value:
            return ResolvedVariable(all_value, ALL_TEXT, True, all_value=self.interpolate_string(all_value, "glob"))
        saved = [self._string(option.get("value")) for option in model.get("options") or []
                 if isinstance(option, dict) and option.get("value") not in (None, ALL_VALUE)]
        values: list[str] = []
        reason = ""
        if model.get("type") == "custom":
            values = saved or [option["value"] for option in parse_custom_query(model.get("query"))]
        elif saved and (model.get("refresh") == 0 or self.resolver is None):
            values = saved
        elif self.resolver is not None and model:
            try:
                values = [option["value"] for option in self.resolver(model, self)]
            except (ValueError, RuntimeError) as error_inst:
                reason = f" ({error_inst})"
        if not values:
            raise ValueError(f"Variable {name} is $__all and its values could not be resolved{reason}: pass "
                             f"variables={{'{name}': [...]}}, see get_variable_options")
        if len(values) > self.max_all_values:
            raise ValueError(f"Variable {name} is $__all with {len(values)} values, more than {self.max_all_values}: pass "
                             f"the values you need, variables={{'{name}': [...]}}")
        return ResolvedVariable(values, ALL_TEXT, True)

    @staticmethod
    def _string(value: Any) -> str:
        """
        A value as a string, booleans in JSON form.

        :param value:
        :return:
        """

        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    @staticmethod
    def _text(text: Any, values: list[str]) -> str:
        """
        The current text, multi values joined with " + " as Grafana shows them.

        :param text:
        :param values:
        :return:
        """

        if isinstance(text, list) and text:
            return " + ".join(str(item) for item in text)
        if isinstance(text, str) and text:
            return text
        return " + ".join(values)

    def _use(self, name: str, resolved: ResolvedVariable) -> None:
        """
        Record the value used.

        :param name:
        :param resolved:
        :return:
        """

        self.used[name] = resolved.value if resolved.all_value is None else resolved.all_value

    def values_of(self, name: str) -> list[str]:
        """
        A variable's values as a list (used, so recorded).

        :param name:
        :return:
        """

        resolved = self.resolve(name)
        self._use(name, resolved)
        return resolved.values

    def reference(self, text: Any) -> str | None:
        """
        The variable a field is exactly a reference to: "$var", "${var}" or "[[var]]".

        :param text:
        :return: None if the field is not exactly one known variable
        """

        match = REFERENCE_REGEX.match(text) if isinstance(text, str) else None
        if match is None:
            return None
        name = match.group(1) or match.group(2) or match.group(3)
        return name if self.has(name) and not name.startswith("__") else None

    def format(self, name: str, variable_format: str | None, kind: str) -> str:
        """
        A variable formatted: the explicit format, else the data source default.

        :param name:
        :param variable_format: one of FORMATS, None - the data source default. Unknown: the default plus a warning.
        :param kind: see datasource_kind
        :return:
        """

        resolved = self.resolve(name)
        self._use(name, resolved)
        if variable_format is not None and variable_format not in FORMATS:
            self.warnings.append(f"Unknown format :{variable_format} of variable {name}: the data source default was used")
            variable_format = None
        if resolved.all_value is not None:
            return ALL_TEXT if variable_format == "text" else resolved.all_value
        if variable_format is None:
            return self.default_format(resolved, kind)
        return self.explicit_format(name, resolved, variable_format)

    @staticmethod
    def default_format(resolved: ResolvedVariable, kind: str) -> str:
        """
        The data source's own formatting. SQL: 'a','b' (a single value quoted only for multi variables). InfluxQL and
        Prometheus: the regex (a|b), escaped (a single value escaped only for multi variables). Others: Grafana's
        default glob {a,b}.

        :param resolved:
        :param kind: see datasource_kind
        :return:
        """

        value = resolved.value
        if kind == "sql":
            if isinstance(value, list):
                return ",".join(sql_quote(item) for item in value)
            return sql_quote(value) if resolved.multi else value.replace("'", "''")
        if kind in ("influxdb", "prometheus"):
            escape = prometheus_regex_escape if kind == "prometheus" else regex_escape
            if isinstance(value, list):
                escaped = [escape(item) for item in value]
                return escaped[0] if len(escaped) == 1 else "(" + "|".join(escaped) + ")"
            return escape(value) if resolved.multi else value
        if isinstance(value, list):
            return value[0] if len(value) == 1 else "{" + ",".join(value) + "}"
        return value

    @staticmethod
    def explicit_format(name: str, resolved: ResolvedVariable, variable_format: str) -> str:  # pylint: disable= too-many-return-statements
        """
        Grafana's format modifiers: csv, pipe, regex, singlequote, doublequote, sqlstring, json, raw, text, queryparam.

        :param name:
        :param resolved:
        :param variable_format:
        :return:
        """

        values = resolved.values
        if variable_format in ("csv", "raw"):
            return ",".join(values)
        if variable_format == "pipe":
            return "|".join(values)
        if variable_format == "regex":
            escaped = [regex_escape(item) for item in values]
            return escaped[0] if len(escaped) == 1 else "(" + "|".join(escaped) + ")"
        if variable_format == "singlequote":
            return ",".join("'" + item.replace("'", "\\'") + "'" for item in values)
        if variable_format == "doublequote":
            return ",".join('"' + item.replace('"', '\\"') + '"' for item in values)
        if variable_format == "sqlstring":
            return ",".join(sql_quote(item) for item in values)
        if variable_format == "json":
            return json.dumps(resolved.value)
        if variable_format == "text":
            return resolved.text
        return "&".join(f"var-{quote(name, safe='')}={quote(item, safe='')}" for item in values)

    def interpolate_string(self, text: str, kind: str) -> str:
        """
        Replace the variables of a string. Built-in variables ($__interval, ${__from}...) and unknown names are left
        for the data source backend.

        :param text:
        :param kind: see datasource_kind
        :return:
        """

        def replace(match: re.Match[str]) -> str:
            name = match.group(1) or match.group(2) or match.group(4)
            if name.startswith("__") or not self.has(name):
                return match.group(0)
            if match.group(5):
                self.warnings.append(f"Field path ${{{name}.{match.group(5)}}} is not supported: left as it is")
                return match.group(0)
            return self.format(name, match.group(3) or match.group(6), kind)

        return VARIABLE_REGEX.sub(replace, text)

    def interpolate(self, value: Any, kind: str) -> Any:
        """
        Replace the variables in every string of a value, recursively.

        :param value:
        :param kind: see datasource_kind
        :return: a new value
        """

        if isinstance(value, str):
            return self.interpolate_string(value, kind)
        if isinstance(value, list):
            return [self.interpolate(item, kind) for item in value]
        if isinstance(value, dict):
            return {key: self.interpolate(item, kind) for key, item in value.items()}
        return value

    def single_value(self, text: str, description: str) -> str:
        """
        A field that takes one value (a data source reference, a CloudWatch region): a multi value variable gives its
        first value and a warning.

        :param text:
        :param description: for the warning, e.g. "region"
        :return:
        """

        name = self.reference(text)
        if name is None:
            return self.interpolate_string(text, "glob")
        values = self.values_of(name)
        if len(values) > 1:
            self.warnings.append(f"The {description} takes one value: used {values[0]!r}, the first of ${name}")
        return values[0]

    def interpolate_target(self, target: dict[str, Any], datasource_type: str | None) -> dict[str, Any]:
        """
        A panel target with its variables formatted for the data source. CloudWatch: a dimension value that is exactly
        a variable becomes the list of its values, logGroups entries are expanded to one entry per value of a multi
        value variable, the region takes one value.

        :param target:
        :param datasource_type:
        :return: a new target
        """

        kind = datasource_kind(datasource_type)
        target = copy.deepcopy(target)
        if kind != "cloudwatch":
            return self.interpolate(target, kind)
        special: dict[str, Any] = {}
        if isinstance(target.get("dimensions"), dict):
            special["dimensions"] = self._cloudwatch_dimensions(target.pop("dimensions"))
        if isinstance(target.get("logGroups"), list):
            special["logGroups"] = self._cloudwatch_log_groups(target.pop("logGroups"))
        if isinstance(target.get("logGroupNames"), list):
            special["logGroupNames"] = self._expand_list(target.pop("logGroupNames"))
        if isinstance(target.get("region"), str):
            special["region"] = self.single_value(target.pop("region"), "region")
        target = self.interpolate(target, kind)
        target.update(special)
        return target

    def _expand_list(self, items: list[Any]) -> list[Any]:
        """
        List items that are exactly a variable become its values.

        :param items:
        :return:
        """

        ret: list[Any] = []
        for item in items:
            name = self.reference(item)
            if name is not None:
                ret.extend(self.values_of(name))
            else:
                ret.append(self.interpolate(item, "glob"))
        return ret

    def _cloudwatch_dimensions(self, dimensions: dict[str, Any]) -> dict[str, Any]:
        """
        CloudWatch dimensions: a value that is exactly a variable becomes the list of its values.

        :param dimensions:
        :return:
        """

        ret: dict[str, Any] = {}
        for key, value in dimensions.items():
            key = self.single_value(key, "dimension key") if isinstance(key, str) else key
            if isinstance(value, list):
                ret[key] = self._expand_list(value)
            elif isinstance(value, str) and self.reference(value) is not None:
                ret[key] = self.values_of(self.reference(value) or "")
            else:
                ret[key] = self.interpolate(value, "glob")
        return ret

    def _cloudwatch_log_groups(self, entries: list[Any]) -> list[Any]:
        """
        CloudWatch Logs logGroups: an entry whose arn or name is exactly a multi value variable is expanded to one
        {"arn", "name"} entry per value.

        :param entries:
        :return:
        """

        ret: list[Any] = []
        for entry in entries:
            if not isinstance(entry, dict):
                ret.append(entry)
                continue
            name = self.reference(entry.get("arn")) or self.reference(entry.get("name"))
            values = self.values_of(name) if name is not None else []
            if len(values) < 2:
                ret.append(self.interpolate(entry, "glob"))
                continue
            for value in values:
                expanded = self.interpolate({key: item for key, item in entry.items() if key not in ("arn", "name")}, "glob")
                for key in ("arn", "name"):
                    if key in entry:
                        expanded[key] = value if self.reference(entry[key]) == name else self.interpolate(entry[key], "glob")
                ret.append(expanded)
        return ret
