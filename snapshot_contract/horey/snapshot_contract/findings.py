"""
The finding model shared by the snapshot comparison and the single-snapshot health check, and the catalog that makes a
finding of a product's category: severity and classification from the category table, changed by the conditions that
hold, the title filled from the location, the next steps whose fields are known. Pure value logic: the engine groups,
orders and judges findings (horey.infrastructure_api.snapshot_engine.findings).
"""

import dataclasses
import json
from typing import Any, Iterable, Mapping

from horey.snapshot_contract.hashing import json_sha256
from horey.snapshot_contract.model import FindingCategory, FindingSettings

COMPACT_TEXT_LENGTH = 500


def short_text(value: Any, length: int = COMPACT_TEXT_LENGTH) -> Any:
    """
    A value cut for the outputs: strings to length characters, other values to their JSON.

    :param value:
    :param length:
    :return:
    """

    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return text if len(text) <= length else text[:length] + "...[truncated]"


def plural(count: int, word: str) -> str:
    """
    "1 panel", "2 panels".

    :param count:
    :param word:
    :return:
    """

    return f"{count} {word}" if count == 1 else f"{count} {word}s"


@dataclasses.dataclass
class Finding:  # pylint: disable= too-many-instance-attributes
    """
    One problem or difference. location: the product's location keys that apply. message: the masked key text (grouping
    and ids). evidence: [{"side": "before"/"after"/"snapshot", "snapshot_id", "path", "pointer"}]. urls: links to the
    item, {"before", "after"}. occurrences: grouped findings only. settings: the product's FindingSettings (serialized
    names, id keys, order), never serialized.
    """

    category: str
    severity: str
    classification: str
    title: str
    location: dict[str, Any]
    message: str = ""
    before: Any = None
    after: Any = None
    details: dict[str, Any] = dataclasses.field(default_factory=dict)
    evidence: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    urls: dict[str, str] = dataclasses.field(default_factory=dict)
    hint: str = ""
    next_steps: list[str] = dataclasses.field(default_factory=list)
    path: str = ""
    occurrences: dict[str, Any] | None = None
    id: str = ""
    settings: FindingSettings | None = dataclasses.field(default=None, repr=False, compare=False)

    @property
    def url(self) -> str | None:
        """
        The link to the item on the current (after) server, else the before one.

        :return:
        """

        return self.urls.get("after") or self.urls.get("before")

    @property
    def url_key(self) -> str:
        """
        The serialized name of url, e.g. "grafana_url".

        :return:
        """

        return self.settings.url_key if self.settings is not None else "url"

    @property
    def urls_key(self) -> str:
        """
        The serialized name of urls, e.g. "grafana_urls".

        :return:
        """

        return self.settings.urls_key if self.settings is not None else "urls"

    def compute_id(self) -> str:
        """
        Stable hash of the category, the identifying location keys and the masked message: the same problem gets the
        same id in later comparisons. Grouped findings: the category and the message.

        :return:
        """

        if self.occurrences:
            key: list[Any] = [self.category, "group", self.message]
        else:
            id_keys = self.settings.location_id_keys if self.settings is not None else tuple(sorted(self.location))
            key = [self.category, {name: self.location[name] for name in id_keys if self.location.get(name) is not None}, self.message]
        self.id = "f-" + json_sha256(key)[:12]
        return self.id

    def to_full(self) -> dict[str, Any]:
        """
        Everything, for the files and get_finding.

        :return:
        """

        ret = {"id": self.id, "severity": self.severity, "classification": self.classification, "category": self.category,
               "title": self.title, "location": self.location, "message": self.message, "before": self.before, "after": self.after,
               "details": self.details, "evidence": self.evidence, self.url_key: self.url, self.urls_key: self.urls,
               "hint": self.hint, "next_steps": self.next_steps, "path": self.path}
        if self.occurrences:
            ret["occurrences"] = self.occurrences
        return ret

    def to_compact(self, max_locations: int = 10) -> dict[str, Any]:
        """
        The compact form of the tool lists: values cut to COMPACT_TEXT_LENGTH, the first max_locations occurrences.

        :param max_locations:
        :return:
        """

        ret: dict[str, Any] = {"id": self.id, "severity": self.severity, "classification": self.classification, "category": self.category,
                               "title": short_text(self.title, 300), "location": self.location}
        for key in ("before", "after"):
            value = getattr(self, key)
            if value not in (None, "", [], {}):
                ret[key] = short_text(value)
        if self.url:
            ret[self.url_key] = self.url
        if self.next_steps:
            ret["next_steps"] = [short_text(step, 600) for step in self.next_steps[:3]]
        if self.occurrences:
            locations = self.occurrences.get("locations") or []
            ret["occurrences"] = {"count": self.occurrences.get("count", len(locations)),
                                  "locations": [location.get("location", location) for location in locations[:max_locations]],
                                  "truncated": len(locations) > max_locations}
        return ret

    @classmethod
    def from_dict(cls, values: dict[str, Any], settings: FindingSettings | None = None) -> "Finding":
        """
        A finding from to_full: the urls under the settings' name (or "urls").

        :param values:
        :param settings:
        :return:
        """

        fields = {field.name for field in dataclasses.fields(cls)} - {"settings"}
        values = dict(values)
        if settings is not None and settings.urls_key in values and "urls" not in values:
            values["urls"] = values.pop(settings.urls_key)
        return cls(**{key: value for key, value in values.items() if key in fields}, settings=settings)


def occurrence_locations(finding: Finding) -> list[dict[str, Any]]:
    """
    The locations of a finding: its occurrences, else its own location.

    :param finding:
    :return:
    """

    if finding.occurrences:
        return [occurrence.get("location") or {} for occurrence in finding.occurrences.get("locations") or []]
    return [finding.location]


class _Display(dict):
    """
    Title fields: missing ones show as "?".
    """

    def __missing__(self, key: str) -> str:
        return "?"


class _StrictDisplay(dict):
    """
    Next step fields: a missing or empty field drops the step (KeyError).
    """

    def __missing__(self, key: str) -> Any:
        raise KeyError(key)

    def __getitem__(self, key: str) -> Any:
        value = dict.__getitem__(self, key) if key in self else self.__missing__(key)
        if value in (None, "", "?"):
            raise KeyError(key)
        return value


class FindingCatalog:
    """
    A product's finding categories and settings: makes the findings of its categories.
    """

    def __init__(self, categories: Mapping[str, FindingCategory], settings: FindingSettings) -> None:
        self.categories = dict(categories)
        self.settings = settings

    @property
    def category_ids(self) -> tuple[str, ...]:
        """
        The category ids, in table order.

        :return:
        """

        return tuple(self.categories)

    @property
    def data_categories(self) -> frozenset[str]:
        """
        The categories of data findings.

        :return:
        """

        return frozenset(name for name, category in self.categories.items() if category.data)

    def new_finding(self, category: str, location: dict[str, Any], conditions: Iterable[str] = (), **fields: Any) -> Finding:
        """
        A finding of a category: severity and classification from the table, changed by the conditions that hold (in
        table order), the title filled from the location and fields, the next steps whose fields are known.

        :param category: a key of the categories
        :param location:
        :param conditions: names of the category's conditions that hold
        :param fields: message, before, after, details, evidence, urls, path, severity / classification (explicit
            overrides), step_fields (more fields for the next step templates)
        :return:
        """

        spec = self.categories[category]
        conditions = set(conditions)
        severity, classification = spec.severity, spec.classification
        for condition, condition_severity, condition_classification in spec.conditions:
            if condition in conditions:
                severity = condition_severity or severity
                classification = condition_classification or classification
        severity = fields.pop("severity", None) or severity
        classification = fields.pop("classification", None) or classification
        step_fields = fields.pop("step_fields", None) or {}
        location = {key: value for key, value in location.items() if key in self.settings.location_keys and value not in (None, "")}
        display = _Display({**step_fields, **location, "message": short_text(fields.get("message") or "", 200),
                            "before": short_text(fields.get("before"), 120), "after": short_text(fields.get("after"), 120),
                            **self.settings.display_fields(location)})
        next_steps = []
        for template in spec.next_steps:
            try:
                next_steps.append(template.format_map(_StrictDisplay(display)))
            except KeyError:
                continue
        return Finding(category=category, severity=severity, classification=classification, title=spec.title.format_map(display),
                       location=location, hint=spec.hint, next_steps=next_steps, settings=self.settings, **fields)
