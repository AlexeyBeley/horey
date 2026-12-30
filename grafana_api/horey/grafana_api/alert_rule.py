"""
Grafana managed alert rule: the rules.alerting.grafana.app/v1beta1 AlertRule object.
"""

import copy
import re
from typing import Any

from horey.common_utils.common_utils import CommonUtils
from horey.grafana_api.grafana_object import GrafanaObject


class AlertRule(GrafanaObject):
    """
    Grafana managed alert rule. Kubernetes style object, as Dashboard: metadata, spec, status.
    metadata.name is the rule uid, the folder is an annotation, the group is a pair of labels.
    """

    API_VERSION = "rules.alerting.grafana.app/v1beta1"
    KIND = "AlertRule"
    FOLDER_ANNOTATION_KEY = "grafana.app/folder"
    # The server adds it to metadata.labels, the list labelSelector filters on it.
    FOLDER_LABEL_KEY = "grafana.app/folder"
    GROUP_LABEL_KEY = "grafana.com/group"
    GROUP_INDEX_LABEL_KEY = "grafana.com/group-index"
    ALLOW_GROUP_WRITES_ANNOTATION_KEY = "alerting.grafana.app/allow-group-writes"
    # Server managed: never set by this client, preserved on update.
    PROVENANCE_ANNOTATION_KEY = "grafana.com/provenance"
    EXPRESSION_DATASOURCE_UID = "__expr__"
    # Recognized in server copies, never sent: "-100" is the legacy uid of the expression data source.
    EXPRESSION_DATASOURCE_UIDS = ("__expr__", "-100")
    MAX_NAME_LENGTH = 40
    MAX_TITLE_LENGTH = 190
    MAX_GROUP_LENGTH = 190
    MAX_LABEL_VALUE_LENGTH = 63
    BASE_EVALUATION_INTERVAL_SECONDS = 10
    NO_DATA_STATES = ("NoData", "Ok", "Alerting", "KeepLast")
    EXEC_ERR_STATES = ("Error", "Ok", "Alerting", "KeepLast")
    NOTIFICATION_SETTINGS_TYPES = ("SimplifiedRouting", "NamedRoutingTree")
    DEFAULT_NOTIFICATION_SETTINGS_TYPE = "SimplifiedRouting"
    RESERVED_LABEL_KEYS = ("grafana_folder",)
    NAME_REGEX = GrafanaObject.UID_REGEX
    GROUP_INDEX_REGEX = re.compile(r"^[+-]?[0-9]+$")
    LABEL_VALUE_REGEX = re.compile(r"^(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?$")
    DURATION_REGEX = re.compile(r"^(?:(\d+)y)?(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?:(\d+)ms)?$", re.ASCII)
    # Milliseconds per DURATION_REGEX group: y (365d), w, d, h, m, s, ms.
    DURATION_UNITS = (365 * 86400000, 7 * 86400000, 86400000, 3600000, 60000, 1000, 1)
    NOTIFICATION_SETTINGS_LIST_KEYS = ("groupBy", "muteTimeIntervals", "activeTimeIntervals")
    NOTIFICATION_SETTINGS_DURATION_KEYS = ("groupWait", "groupInterval", "repeatInterval")

    def __init__(self, dict_src: dict[str, Any] | None = None):
        super().__init__()
        self.metadata: dict[str, Any] = {}
        self.spec: dict[str, Any] = {}
        self.status: dict[str, Any] = {}
        self.api_version: str | None = None
        self.kind: str | None = None
        self.update_from_raw_response(dict_src or {})

    def update_from_raw_response(self, dict_src: dict[str, Any]) -> None:
        """
        Update from server response. The dict is deep copied, the object never shares it with the caller.

        :param dict_src:
        :return:
        """

        CommonUtils.init_from_api_dict(self, copy.deepcopy(dict_src))

    @property
    def name(self) -> str | None:
        """
        metadata.name - the rule uid.

        :return:
        """

        return (self.metadata or {}).get("name")

    @property
    def title(self) -> str | None:
        """
        spec.title

        :return:
        """

        return (self.spec or {}).get("title")

    @property
    def folder_uid(self) -> str | None:
        """
        Folder uid from the grafana.app/folder annotation.

        :return:
        """

        return self._metadata_map("annotations").get(self.FOLDER_ANNOTATION_KEY)

    @property
    def group(self) -> str | None:
        """
        Group name from the grafana.com/group label. None - the rule is not in a group.

        :return:
        """

        return self._metadata_map("labels").get(self.GROUP_LABEL_KEY)

    @property
    def group_index(self) -> int | None:
        """
        Position in the group from the grafana.com/group-index label.

        :return:
        """

        value = self._metadata_map("labels").get(self.GROUP_INDEX_LABEL_KEY)
        return None if value is None else int(value)

    @property
    def resource_version(self) -> str | None:
        """
        metadata.resourceVersion - optimistic concurrency token sent back on update.

        :return:
        """

        return (self.metadata or {}).get("resourceVersion") or None

    def set_folder_uid(self, folder_uid: str) -> None:
        """
        Set the folder annotation.

        :param folder_uid:
        :return:
        """

        self._mutable_metadata_map("annotations")[self.FOLDER_ANNOTATION_KEY] = folder_uid

    def set_group(self, group: str, index: int) -> None:
        """
        Set both group labels and the allow-group-writes annotation the server requires when they are sent.

        :param group: group name
        :param index: position of the rule in the group
        :return:
        """

        labels = self._mutable_metadata_map("labels")
        labels[self.GROUP_LABEL_KEY] = group
        labels[self.GROUP_INDEX_LABEL_KEY] = str(index)
        self._mutable_metadata_map("annotations")[self.ALLOW_GROUP_WRITES_ANNOTATION_KEY] = "true"

    def _metadata_map(self, key: str) -> dict[str, Any]:
        """
        metadata.annotations or metadata.labels, empty dict when missing. Read only.

        :param key:
        :return:
        """

        value = (self.metadata or {}).get(key)
        return value if isinstance(value, dict) else {}

    def _mutable_metadata_map(self, key: str) -> dict[str, Any]:
        """
        metadata.annotations or metadata.labels, created when missing.

        :param key:
        :return:
        """

        if self.metadata is None:
            self.metadata = {}
        if not isinstance(self.metadata.get(key), dict):
            self.metadata[key] = {}
        return self.metadata[key]

    @staticmethod
    def parse_duration(value: str) -> int:
        """
        Prometheus duration to milliseconds: units y (365d), w, d, h, m, s, ms in this order, each at most once.
        "0" is valid. "60s" and "1m" both return 60000.

        :param value:
        :return: milliseconds
        """

        if value == "0":
            return 0
        match = AlertRule.DURATION_REGEX.fullmatch(value) if isinstance(value, str) else None
        if match is None or all(group is None for group in match.groups()):
            raise ValueError(f"Invalid duration {value!r}, expected Prometheus format, e.g. '0s', '5m', '1h30m'")
        return sum(int(group) * unit for group, unit in zip(match.groups(), AlertRule.DURATION_UNITS) if group is not None)

    @staticmethod
    def build_server_side_expression(ref_id: str, model: dict[str, Any], source: bool = False) -> dict[str, Any]:
        """
        Server side expression ("__expr__" data source) for spec["expressions"][ref_id]. See the GrafanaAPI
        build_alert_*_expression builders.

        :param ref_id:
        :param model: the expression type specific fields, e.g. {"type": "math", "expression": "$A > 0"}
        :param source: this expression is the alert condition (non-zero - firing).
        :return:
        """

        ret: dict[str, Any] = {"datasourceUID": AlertRule.EXPRESSION_DATASOURCE_UID,
                               "model": {"refId": ref_id, **model,
                                         "datasource": {"type": AlertRule.EXPRESSION_DATASOURCE_UID,
                                                        "uid": AlertRule.EXPRESSION_DATASOURCE_UID}}}
        if source:
            ret["source"] = True
        return ret

    @staticmethod
    def validate_label_value(value: str, description: str = "label value", allow_empty: bool = True) -> None:
        """
        Kubernetes label value, i.e. usable in a labelSelector: at most 63 characters, alphanumeric at both ends,
        "-", "_" and "." inside.

        :param value:
        :param description: for the error
        :param allow_empty:
        :return: None, raises ValueError
        """

        if not isinstance(value, str) or len(value) > AlertRule.MAX_LABEL_VALUE_LENGTH or \
                AlertRule.LABEL_VALUE_REGEX.fullmatch(value) is None or (not allow_empty and not value):
            raise ValueError(f"Invalid {description} {value!r}: expected a{'' if allow_empty else ' non-empty'} label "
                             f"value, at most {AlertRule.MAX_LABEL_VALUE_LENGTH} characters matching "
                             f"{AlertRule.LABEL_VALUE_REGEX.pattern}")

    @staticmethod
    def validate_group_rules(rules: list["AlertRule"]) -> None:
        """
        Rules of one group: unique names, unique titles, one trigger.interval (compared by duration).

        :param rules:
        :return: None, raises ValueError
        """

        for attribute in ["name", "title"]:
            values = [getattr(rule, attribute) for rule in rules]
            duplicates = sorted({str(value) for value in values if values.count(value) > 1})
            if duplicates:
                raise ValueError(f"Alert rule {attribute}s must be unique in a group, duplicates: {duplicates}")
        intervals: dict[int, list[str | None]] = {}
        for rule in rules:
            interval = ((rule.spec or {}).get("trigger") or {}).get("interval")
            try:
                intervals.setdefault(AlertRule.parse_duration(interval), []).append(rule.name)
            except ValueError as error_inst:
                raise ValueError(f"Alert rule '{rule.name}' spec.trigger.interval: {error_inst}") from error_inst
        if len(intervals) > 1:
            raise ValueError(f"The rules of a group must have the same trigger.interval, got (ms: rules) {intervals}")

    def validate(self) -> None:
        """
        Client side copy of the server validation, so a broken rule fails before any write.

        :return: None, raises ValueError naming the rule and every broken check.
        """

        errors = self._validate_metadata() + self._validate_spec() + self._validate_expressions() + \
            self._validate_notification_settings()
        if errors:
            raise ValueError(f"Alert rule '{self.name}' (title '{self.title}') is invalid: {'; '.join(errors)}")

    def _validate_metadata(self) -> list[str]:
        """
        Name, folder and group.

        :return: errors
        """

        errors = []
        name = self.name
        if not isinstance(name, str) or not name:
            errors.append("metadata.name is required")
        else:
            if len(name) > self.MAX_NAME_LENGTH:
                errors.append(f"metadata.name is longer than {self.MAX_NAME_LENGTH} characters")
            if self.NAME_REGEX.fullmatch(name) is None:
                errors.append(f"metadata.name must match {self.NAME_REGEX.pattern}")
        folder_uid = self.folder_uid
        if not isinstance(folder_uid, str) or not folder_uid:
            errors.append(f"folder uid annotation '{self.FOLDER_ANNOTATION_KEY}' is required")
        return errors + self._validate_group()

    def _validate_group(self) -> list[str]:
        """
        Group labels: both or neither, the allow-group-writes annotation when set.

        :return: errors
        """

        labels = self._metadata_map("labels")
        group, index = labels.get(self.GROUP_LABEL_KEY), labels.get(self.GROUP_INDEX_LABEL_KEY)
        if group is None and index is None:
            return []
        if group is None or index is None:
            return [f"group labels '{self.GROUP_LABEL_KEY}' and '{self.GROUP_INDEX_LABEL_KEY}' must be set together"]
        errors = []
        if not isinstance(group, str) or not group:
            errors.append(f"group label '{self.GROUP_LABEL_KEY}' must not be empty")
        elif len(group) > self.MAX_GROUP_LENGTH:
            errors.append(f"group label '{self.GROUP_LABEL_KEY}' is longer than {self.MAX_GROUP_LENGTH} characters")
        if not isinstance(index, str) or self.GROUP_INDEX_REGEX.fullmatch(index) is None:
            errors.append(f"group index label '{self.GROUP_INDEX_LABEL_KEY}' must be an integer string, got {index!r}")
        if self._metadata_map("annotations").get(self.ALLOW_GROUP_WRITES_ANNOTATION_KEY) != "true":
            errors.append(f"annotation '{self.ALLOW_GROUP_WRITES_ANNOTATION_KEY}' must be 'true' when a group is set")
        return errors

    def _validate_spec(self) -> list[str]:
        """
        Title, durations, states, labels and annotations.

        :return: errors
        """

        spec = self.spec or {}
        errors = []
        title = spec.get("title")
        if not isinstance(title, str) or not title:
            errors.append("spec.title is required")
        elif len(title) > self.MAX_TITLE_LENGTH:
            errors.append(f"spec.title is longer than {self.MAX_TITLE_LENGTH} characters")
        errors += self._validate_trigger(spec.get("trigger"))
        for key in ["for", "keepFiringFor"]:
            if spec.get(key) is not None:
                errors += self._validate_duration(f"spec.{key}", spec[key])
        if spec.get("noDataState") not in self.NO_DATA_STATES:
            errors.append(f"spec.noDataState must be one of {self.NO_DATA_STATES}, got {spec.get('noDataState')!r}")
        if spec.get("execErrState") not in self.EXEC_ERR_STATES:
            errors.append(f"spec.execErrState must be one of {self.EXEC_ERR_STATES}, got {spec.get('execErrState')!r}")
        for key in ["labels", "annotations"]:
            value = spec.get(key)
            if value is not None and (not isinstance(value, dict) or
                                      not all(isinstance(item, str) for pair in value.items() for item in pair)):
                errors.append(f"spec.{key} must be a dict of strings")
        labels = spec.get("labels")
        reserved = sorted(key for key in labels if isinstance(key, str) and
                          (key.startswith("__") or key in self.RESERVED_LABEL_KEYS)) if isinstance(labels, dict) else []
        if reserved:
            errors.append(f"spec.labels uses reserved keys {reserved}")
        return errors

    def _validate_trigger(self, trigger: Any) -> list[str]:
        """
        trigger.interval: more than 0, a multiple of the base evaluation interval.

        :param trigger:
        :return: errors
        """

        interval = trigger.get("interval") if isinstance(trigger, dict) else None
        if interval is None:
            return ["spec.trigger.interval is required"]
        errors = self._validate_duration("spec.trigger.interval", interval)
        if errors:
            return errors
        milliseconds = self.parse_duration(interval)
        if milliseconds <= 0 or milliseconds % (self.BASE_EVALUATION_INTERVAL_SECONDS * 1000):
            return [f"spec.trigger.interval must be more than 0 and a multiple of {self.BASE_EVALUATION_INTERVAL_SECONDS}s, "
                    f"got {interval!r}"]
        return []

    def _validate_duration(self, path: str, value: Any) -> list[str]:
        """
        Prometheus duration check.

        :param path: for the error
        :param value:
        :return: errors
        """

        try:
            self.parse_duration(value)
        except ValueError as error_inst:
            return [f"{path}: {error_inst}"]
        return []

    def _validate_expressions(self) -> list[str]:
        """
        Exactly one source (condition) expression, models, relative time ranges of the data source queries.

        :return: errors
        """

        expressions = (self.spec or {}).get("expressions")
        if not isinstance(expressions, dict) or not expressions:
            return ["spec.expressions must be a non-empty dict keyed by refId"]
        errors = []
        sources = [ref_id for ref_id, expression in expressions.items()
                   if isinstance(expression, dict) and expression.get("source") is True]
        if len(sources) != 1:
            errors.append(f"exactly one expression must have source: true (the alert condition), found {sources}")
        for ref_id, expression in expressions.items():
            path = f"spec.expressions.{ref_id}"
            if not isinstance(expression, dict):
                errors.append(f"{path} must be a dict")
                continue
            if not isinstance(expression.get("model"), dict):
                errors.append(f"{path}.model must be a dict")
            if self._expression_datasource_uid(expression) != self.EXPRESSION_DATASOURCE_UID:
                errors += self._validate_relative_time_range(f"{path}.relativeTimeRange", expression.get("relativeTimeRange"))
        return errors

    @classmethod
    def _expression_datasource_uid(cls, expression: dict[str, Any]) -> str | None:
        """
        The expression's data source uid. Server side expressions are "__expr__": the server omits their
        datasourceUID in responses (Grafana 13.4), only model.datasource tells them apart.

        :param expression:
        :return:
        """

        uid = expression.get("datasourceUID") or None
        model = expression.get("model")
        model_datasource = model.get("datasource") if isinstance(model, dict) else None
        model_uid = model_datasource.get("uid") if isinstance(model_datasource, dict) else None
        if uid in cls.EXPRESSION_DATASOURCE_UIDS or (uid is None and model_uid in cls.EXPRESSION_DATASOURCE_UIDS):
            return cls.EXPRESSION_DATASOURCE_UID
        return uid

    def _validate_relative_time_range(self, path: str, time_range: Any) -> list[str]:
        """
        Data source query time range: from and to parse, from > to.

        :param path: for the error
        :param time_range:
        :return: errors
        """

        if not isinstance(time_range, dict):
            return [f"{path} is required for data source queries"]
        errors = self._validate_duration(f"{path}.from", time_range.get("from")) + \
            self._validate_duration(f"{path}.to", time_range.get("to"))
        if errors:
            return errors
        if self.parse_duration(time_range["from"]) <= self.parse_duration(time_range["to"]):
            return [f"{path}.from must be greater than to, got {time_range['from']!r} and {time_range['to']!r}"]
        return []

    def _validate_notification_settings(self) -> list[str]:
        """
        One of the forms: SimplifiedRouting with a receiver or NamedRoutingTree with a routingTree.

        :return: errors
        """

        settings = (self.spec or {}).get("notificationSettings")
        if settings is None:
            return []
        if not isinstance(settings, dict):
            return ["spec.notificationSettings must be a dict"]
        settings_type = settings.get("type")
        if settings_type is not None and settings_type not in self.NOTIFICATION_SETTINGS_TYPES:
            return [f"spec.notificationSettings.type must be one of {self.NOTIFICATION_SETTINGS_TYPES}, got {settings_type!r}"]
        errors = []
        required_key = "routingTree" if settings_type == "NamedRoutingTree" else "receiver"
        if not isinstance(settings.get(required_key), str) or not settings[required_key]:
            errors.append(f"spec.notificationSettings.{required_key} is required for "
                          f"{settings_type or self.DEFAULT_NOTIFICATION_SETTINGS_TYPE}")
        for key in self.NOTIFICATION_SETTINGS_DURATION_KEYS:
            if settings.get(key) is not None:
                errors += self._validate_duration(f"spec.notificationSettings.{key}", settings[key])
        return errors

    def generate_create_request(self) -> dict[str, Any]:
        """
        Create request: metadata name, annotations and labels only (server managed metadata and status dropped).
        The provenance annotation is server managed and never sent.

        :return:
        """

        metadata = {key: copy.deepcopy(self.metadata[key]) for key in ["name", "annotations", "labels"]
                    if key in (self.metadata or {})}
        if isinstance(metadata.get("annotations"), dict):
            metadata["annotations"].pop(self.PROVENANCE_ANNOTATION_KEY, None)
        return {"apiVersion": self.API_VERSION, "kind": self.KIND, "metadata": metadata,
                "spec": copy.deepcopy(self.spec)}

    def generate_update_request(self, current: "AlertRule") -> dict[str, Any]:
        """
        Update (PUT) request replacing the current server copy with this rule.
        current's resourceVersion, current's annotations and labels overlaid with the desired ones (server managed
        annotations, e.g. provenance, are preserved), the desired spec as is. A desired spec without "paused" gets
        the server's spec.paused: a rule paused by hand is not unpaused.

        :param current: the server copy
        :return:
        """

        ret = self.generate_create_request()
        if "paused" not in ret["spec"] and "paused" in (current.spec or {}):
            ret["spec"]["paused"] = copy.deepcopy(current.spec["paused"])
        metadata = ret["metadata"]
        metadata["resourceVersion"] = current.resource_version
        annotations = copy.deepcopy(current._metadata_map("annotations"))
        annotations.update(metadata.get("annotations") or {})
        if self.group is not None:
            annotations[self.ALLOW_GROUP_WRITES_ANNOTATION_KEY] = "true"
        metadata["annotations"] = annotations
        labels = copy.deepcopy(current._metadata_map("labels"))
        labels.update(metadata.get("labels") or {})
        metadata["labels"] = labels
        return ret

    def is_equal(self, current: "AlertRule") -> bool:
        """
        This (desired) rule equals the server copy, see get_differences.

        :param current:
        :return:
        """

        return not self.get_differences(current)

    def get_differences(self, current: "AlertRule") -> list[str]:
        """
        Dotted paths of the fields where this (desired) rule differs from the server copy. Server mutations are not
        differences: added metadata, durations in another form ("300s" == "5m"), defaults added to the expression
        models, notificationSettings.type added.

        :param current: the server copy
        :return:
        """

        return self._metadata_differences(current) + self._spec_differences(current) + \
            self._notification_settings_differences(current) + self._expressions_differences(current)

    def _metadata_differences(self, current: "AlertRule") -> list[str]:
        """
        Name, folder annotation and group labels. The other metadata is ignored.

        :param current:
        :return:
        """

        differences = [] if self.name == current.name else ["metadata.name"]
        if self.folder_uid != current.folder_uid:
            differences.append(f"metadata.annotations.{self.FOLDER_ANNOTATION_KEY}")
        for key in [self.GROUP_LABEL_KEY, self.GROUP_INDEX_LABEL_KEY]:
            if self._metadata_map("labels").get(key) != current._metadata_map("labels").get(key):
                differences.append(f"metadata.labels.{key}")
        return differences

    def _spec_differences(self, current: "AlertRule") -> list[str]:
        """
        Spec fields other than notificationSettings and expressions.
        spec.paused only when the desired spec sets it: a rule paused by hand stays paused (generate_update_request
        keeps the server's value). spec.trigger.interval only for ungrouped rules: the group's interval is the group's
        (GrafanaAPI.provision_alert_rule_group_interval), the server ignores the rule's.

        :param current:
        :return:
        """

        desired_spec, current_spec = self.spec or {}, current.spec or {}
        differences = [f"spec.{key}" for key in ["title", "noDataState", "execErrState"]
                       if desired_spec.get(key) != current_spec.get(key)]
        if "paused" in desired_spec and (desired_spec.get("paused") or False) != (current_spec.get("paused") or False):
            differences.append("spec.paused")
        if self.group is None and not self._durations_equal((desired_spec.get("trigger") or {}).get("interval"),
                                                            (current_spec.get("trigger") or {}).get("interval")):
            differences.append("spec.trigger.interval")
        for key in ["for", "keepFiringFor"]:
            if not self._durations_equal(desired_spec.get(key), current_spec.get(key), default="0s"):
                differences.append(f"spec.{key}")
        for key in ["labels", "annotations"]:
            desired_map, current_map = desired_spec.get(key) or {}, current_spec.get(key) or {}
            differences += [f"spec.{key}.{name}" for name in sorted(set(desired_map) | set(current_map))
                            if name not in desired_map or name not in current_map or desired_map[name] != current_map[name]]
        if desired_spec.get("panelRef") != current_spec.get("panelRef"):
            differences.append("spec.panelRef")
        if desired_spec.get("missingSeriesEvalsToResolve") is not None and \
                desired_spec["missingSeriesEvalsToResolve"] != current_spec.get("missingSeriesEvalsToResolve"):
            differences.append("spec.missingSeriesEvalsToResolve")
        return differences

    def _notification_settings_differences(self, current: "AlertRule") -> list[str]:
        """
        Type (missing is SimplifiedRouting), receiver, routing tree, list fields, group durations, other keys the
        desired rule sets. Keys only the server copy has are ignored.

        :param current:
        :return:
        """

        desired_settings = (self.spec or {}).get("notificationSettings")
        current_settings = (current.spec or {}).get("notificationSettings")
        if desired_settings is None or current_settings is None:
            return [] if desired_settings is None and current_settings is None else ["spec.notificationSettings"]
        path = "spec.notificationSettings"
        differences = []
        if (desired_settings.get("type") or self.DEFAULT_NOTIFICATION_SETTINGS_TYPE) != \
                (current_settings.get("type") or self.DEFAULT_NOTIFICATION_SETTINGS_TYPE):
            differences.append(f"{path}.type")
        for key in ["receiver", "routingTree"]:
            if (desired_settings.get(key) or None) != (current_settings.get(key) or None):
                differences.append(f"{path}.{key}")
        for key in self.NOTIFICATION_SETTINGS_LIST_KEYS:
            if (desired_settings.get(key) or []) != (current_settings.get(key) or []):
                differences.append(f"{path}.{key}")
        for key in self.NOTIFICATION_SETTINGS_DURATION_KEYS:
            if not self._durations_equal(desired_settings.get(key), current_settings.get(key)):
                differences.append(f"{path}.{key}")
        compared = {"type", "receiver", "routingTree", *self.NOTIFICATION_SETTINGS_LIST_KEYS,
                    *self.NOTIFICATION_SETTINGS_DURATION_KEYS}
        differences += [f"{path}.{key}" for key, value in desired_settings.items()
                        if key not in compared and value != current_settings.get(key)]
        return differences

    def _expressions_differences(self, current: "AlertRule") -> list[str]:
        """
        Same refIds, per expression: data source, source, query type, relative time range, model as a recursive
        subset of the server's model (the server adds defaults, e.g. intervalMs, maxDataPoints).

        :param current:
        :return:
        """

        desired_expressions = (self.spec or {}).get("expressions") or {}
        current_expressions = (current.spec or {}).get("expressions") or {}
        differences = [f"spec.expressions.{ref_id}"
                       for ref_id in sorted(set(desired_expressions) ^ set(current_expressions))]
        for ref_id in sorted(set(desired_expressions) & set(current_expressions)):
            path = f"spec.expressions.{ref_id}"
            desired, server = desired_expressions[ref_id] or {}, current_expressions[ref_id] or {}
            if self._expression_datasource_uid(desired) != self._expression_datasource_uid(server):
                differences.append(f"{path}.datasourceUID")
            differences += [f"{path}.{key}" for key, default in [("source", False), ("queryType", "")]
                            if (desired.get(key) or default) != (server.get(key) or default)]
            desired_range, server_range = desired.get("relativeTimeRange") or {}, server.get("relativeTimeRange") or {}
            # Missing range is 0s-0s in Grafana: the server may return it either way for the "__expr__" expressions.
            differences += [f"{path}.relativeTimeRange.{key}" for key in ["from", "to"]
                            if not self._durations_equal(desired_range.get(key), server_range.get(key), default="0s")]
            differences += self._subset_differences(f"{path}.model", desired.get("model"), server.get("model"))
        return differences

    @staticmethod
    def _durations_equal(desired: Any, current: Any, default: str | None = None) -> bool:
        """
        Durations compared by value: "300s" == "5m". Missing values are the default.
        Unparsable values are compared as is.

        :param desired:
        :param current:
        :param default:
        :return:
        """

        desired = default if desired is None else desired
        current = default if current is None else current
        if desired is None or current is None:
            return desired is None and current is None
        try:
            return AlertRule.parse_duration(desired) == AlertRule.parse_duration(current)
        except ValueError:
            return desired == current

    @staticmethod
    def _subset_differences(path: str, desired: Any, current: Any) -> list[str]:
        """
        Recursive subset: every key of a desired dict is in the current dict with a subset-equal value, lists have
        the same length and subset-equal elements in order. Numbers compare numerically (1 == 1.0), bool strictly.

        :param path: dotted path of desired
        :param desired:
        :param current:
        :return: differing paths
        """

        if isinstance(desired, dict):
            if not isinstance(current, dict):
                return [path]
            differences = []
            for key, value in desired.items():
                differences += AlertRule._subset_differences(f"{path}.{key}", value, current[key]) \
                    if key in current else [f"{path}.{key}"]
            return differences
        if isinstance(desired, list):
            if not isinstance(current, list) or len(desired) != len(current):
                return [path]
            differences = []
            for index, (desired_item, current_item) in enumerate(zip(desired, current)):
                differences += AlertRule._subset_differences(f"{path}[{index}]", desired_item, current_item)
            return differences
        if isinstance(desired, bool) or isinstance(current, bool):
            equal = isinstance(desired, bool) and isinstance(current, bool) and desired == current
        elif isinstance(desired, (int, float)) and isinstance(current, (int, float)):
            equal = desired == current
        else:
            equal = type(desired) is type(current) and desired == current
        return [] if equal else [path]
