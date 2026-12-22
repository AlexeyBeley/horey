"""
The value types of the snapshot contract: what a provider declares (storage, finding categories and settings, report
profile), what the engine passes to the provider's hooks (phases, areas, preflight checks and results, options) and
the exceptions both sides use. No logic beyond validation and formatting: the engine owns the state.
"""

import dataclasses
from typing import Any, Callable, ClassVar
from urllib.parse import urlsplit

SEVERITIES = ("critical", "major", "minor", "info")
CLASSIFICATIONS = ("regression", "unknown", "environment_change", "expected_upgrade_change", "pre_existing", "improvement", "current_state")
# The classifications that make a verdict FAIL (critical) or WARN (major).
PROBLEM_CLASSIFICATIONS = frozenset({"regression", "unknown"})
DEFAULT_RETENTION_LIMIT = 3
# The tool names storage messages point to (list them, continue one, read its status, compare, delete one).
DEFAULT_TOOL_NAMES: tuple[tuple[str, str], ...] = (("list", "snapshot_list"), ("create", "snapshot_create"), ("status", "snapshot_status"),
                                                   ("compare", "snapshot_compare"), ("delete", "snapshot_delete"))


@dataclasses.dataclass(frozen=True)
class StorageSettings:
    """
    Where a product's snapshots live and how the storage talks about them.

    product: the storage directory name (and the product name of storage messages), e.g. "grafana_api".
    environment_variable: overrides the storage root, e.g. "HOREY_GRAFANA_SNAPSHOTS_DIR".
    version_block, version_field: where a manifest keeps the product version (manifest[version_block][version_field]);
        listings and summaries show it as "<version_block>_version".
    default_directory: the root when neither a root nor the environment variable is given; None - the engine's default,
        <system temp>/horey_mcp/<product>/snapshots.
    retention_limit: snapshots kept per server (server key), incomplete ones included.
    server_label: messages, e.g. "Grafana server".
    tool_names: (key, tool name) pairs for the messages: list, create, status, compare, delete.
    """

    product: str
    environment_variable: str
    version_block: str
    version_field: str = "version"
    default_directory: str | None = None
    retention_limit: int = DEFAULT_RETENTION_LIMIT
    server_label: str = "server"
    tool_names: tuple[tuple[str, str], ...] = DEFAULT_TOOL_NAMES

    def tool(self, key: str) -> str:
        """
        The tool name messages use for an action.

        :param key: list, create, status, compare or delete
        :return:
        """

        return dict(self.tool_names).get(key) or dict(DEFAULT_TOOL_NAMES)[key]

    @property
    def version_key(self) -> str:
        """
        The key of the product version in listings and summaries, e.g. "grafana_version".

        :return:
        """

        return f"{self.version_block}_version"

    def product_version(self, manifest: dict[str, Any]) -> Any:
        """
        The product version a manifest records.

        :param manifest:
        :return:
        """

        block = manifest.get(self.version_block)
        return block.get(self.version_field) if isinstance(block, dict) else None


def downgrade(severity: str) -> str:
    """
    One severity level lower: critical -> major -> minor -> info.

    :param severity:
    :return:
    """

    index = SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES) - 1
    return SEVERITIES[min(index + 1, len(SEVERITIES) - 1)]


@dataclasses.dataclass(frozen=True)
class FindingCategory:
    """
    A finding category: its defaults and what changes them. The provider's table of categories drives the engine: a new
    category or a changed severity needs no engine change.

    severity, classification: the defaults (SEVERITIES, CLASSIFICATIONS).
    title: a format template over the location, the display fields and message / before / after; missing fields show "?".
    hint: likely causes.
    next_steps: format templates of tool calls; a step is offered only when all its fields are known.
    conditions: (name, severity or None, classification or None), applied in this order when the name holds.
    data: a data finding (the classification rules of data apply to it, e.g. a panel's query results).
    """

    severity: str
    classification: str
    title: str
    hint: str = ""
    next_steps: tuple[str, ...] = ()
    conditions: tuple[tuple[str, str | None, str | None], ...] = ()
    data: bool = False


def _no_display_fields(location: dict[str, Any]) -> dict[str, Any]:
    """
    Default FindingSettings.display_fields: none.

    :param location:
    :return:
    """

    del location
    return {}


def _no_sort_key(location: dict[str, Any]) -> tuple[Any, ...]:
    """
    Default FindingSettings.location_sort_key: none.

    :param location:
    :return:
    """

    del location
    return ()


@dataclasses.dataclass(frozen=True)
class FindingSettings:
    """
    How a product's findings are located, identified, titled, linked and ordered.

    location_keys: the location keys a finding keeps (others are dropped), in order.
    location_id_keys: the location keys that identify a finding: with the category and the masked message they make its
        id, so the same problem gets the same id in later comparisons (titles are left out: they can change).
    url_key, urls_key: the serialized names of Finding.url and Finding.urls, e.g. "grafana_url", "grafana_urls".
    display_fields: location -> extra title fields, e.g. {"dashboard": <its title or uid>}.
    location_sort_key: location -> the order of findings after severity and classification.
    """

    location_keys: tuple[str, ...]
    location_id_keys: tuple[str, ...]
    url_key: str = "url"
    urls_key: str = "urls"
    display_fields: Callable[[dict[str, Any]], dict[str, Any]] = _no_display_fields
    location_sort_key: Callable[[dict[str, Any]], tuple[Any, ...]] = _no_sort_key


def _default_comparison_sides(summary: dict[str, Any]) -> list[str]:
    """
    Default ReportProfile.comparison_sides: the snapshot ids and creation times.

    :param summary: a comparison summary
    :return: Markdown lines
    """

    inputs = summary.get("inputs") or {}
    before, after = inputs.get("before") or {}, inputs.get("after") or {}
    return [f"Before: `{before.get('snapshot_id')}` ({before.get('created')}). After: `{after.get('snapshot_id')}` ({after.get('created')}).", ""]


def _default_health_header(manifest: dict[str, Any]) -> list[str]:
    """
    Default ReportProfile.health_header: label, anchor and status.

    :param manifest:
    :return: Markdown lines
    """

    return [f"Label `{manifest.get('label')}`, anchor {manifest.get('anchor')}, status {manifest.get('status')}.", ""]


@dataclasses.dataclass(frozen=True)
class ReportProfile:
    """
    The product's parts of the human readable reports.

    title: the product name of the report titles, e.g. "Grafana".
    upgrade_risk_categories: health findings listed as upgrade risks instead of problems that exist now.
    headline: finding -> a one-line sentence for some categories (None - the finding's title); None - titles only.
    always_headline_categories: categories that always make a headline (e.g. the product version change).
    comparison_sides: comparison summary -> the Markdown lines describing the before and after snapshots.
    health_header: manifest -> the Markdown lines describing the snapshot under the health report's title.
    link_text: the text of a finding's link.
    occurrence_keys: the location keys shown per occurrence of a grouped finding.
    """

    title: str = "Product"
    upgrade_risk_categories: tuple[str, ...] = ()
    headline: Callable[[Any], str | None] | None = None
    always_headline_categories: tuple[str, ...] = ()
    comparison_sides: Callable[[dict[str, Any]], list[str]] = _default_comparison_sides
    health_header: Callable[[dict[str, Any]], list[str]] = _default_health_header
    link_text: str = "open"
    occurrence_keys: tuple[str, ...] = ()


class SnapshotError(RuntimeError):
    """
    A snapshot can not be created or continued; the message says why and what to do. Raised by a phase, it fails the
    snapshot.
    """


class BudgetStop(Exception):
    """
    The call's time budget does not allow the item: it stays pending for the next call.
    """


@dataclasses.dataclass(frozen=True)
class Identity:
    """
    The server a provider captures. server_key groups retention, locks and "one incomplete snapshot per server";
    server_host names it in messages; server_url is the link base (never with credentials).
    """

    server_key: str
    server_host: str
    server_url: str

    def to_dict(self) -> dict[str, str]:
        """
        The manifest keys.

        :return:
        """

        return {"server_key": self.server_key, "server_host": self.server_host, "server_url": self.server_url}

    @classmethod
    def from_address(cls, address: str, namespace: str | None = None) -> "Identity":
        """
        The identity of a server address: the key is the normalized scheme, host, port and path, plus the namespace when
        given; the url has no credentials and no default port.

        :param address: e.g. "https://user-horey:password-horey@grafana.horey.com/"
        :param namespace: e.g. a Grafana org namespace; None - not part of the key
        :return:
        """

        parts = urlsplit(address)
        scheme = (parts.scheme or "http").lower()
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if scheme == "https" else 80)
        path = parts.path.rstrip("/")
        default_port = port == (443 if scheme == "https" else 80)
        key = f"{scheme}://{host}:{port}{path}" + (f"|{namespace}" if namespace is not None else "")
        return cls(server_key=key, server_host=host, server_url=f"{scheme}://{host}{'' if default_port else f':{port}'}{path}")


@dataclasses.dataclass(frozen=True)
class Phase:
    """
    A capture phase: run(ctx) returns True when the phase is finished, False when the budget stopped it (it continues
    in the next call). A phase skips what is done, so it can run again.
    """

    name: str
    run: Callable[[Any], bool]


@dataclasses.dataclass(frozen=True)
class Area:
    """
    A comparison area: run(ctx) adds its findings through the context.
    """

    name: str
    run: Callable[[Any], None]


PREFLIGHT_PASSED, PREFLIGHT_FAILED, PREFLIGHT_NOT_AVAILABLE, PREFLIGHT_WARNING = "passed", "failed", "not_available", "warning"
PREFLIGHT_OUTCOMES = (PREFLIGHT_PASSED, PREFLIGHT_FAILED, PREFLIGHT_NOT_AVAILABLE, PREFLIGHT_WARNING)


@dataclasses.dataclass
class PreflightResult:
    """
    The outcome of one preflight check. failed blocks the snapshot (a required check); not_available (an unknown route,
    a plugin not installed) and warning (e.g. a metric without datapoints) do not. data: what later checks or the
    manifest need (e.g. the server version).
    """

    outcome: str
    message: str = ""
    status_code: int | None = None
    request: str = ""
    data: dict[str, Any] = dataclasses.field(default_factory=dict)
    duration_ms: int = 0

    @classmethod
    def passed(cls, data: dict[str, Any] | None = None, message: str = "") -> "PreflightResult":
        """
        A passed check.

        :param data:
        :param message:
        :return:
        """

        return cls(PREFLIGHT_PASSED, message, data=dict(data or {}))

    @classmethod
    def failed(cls, message: str, status_code: int | None = None, request: str = "") -> "PreflightResult":
        """
        A failed check.

        :param message: what failed and why, sanitized
        :param status_code:
        :param request: e.g. "GET _cluster/health"
        :return:
        """

        return cls(PREFLIGHT_FAILED, message, status_code, request)

    @classmethod
    def not_available(cls, message: str, status_code: int | None = None, request: str = "") -> "PreflightResult":
        """
        The endpoint does not exist on this server (not blocking).

        :param message:
        :param status_code:
        :param request:
        :return:
        """

        return cls(PREFLIGHT_NOT_AVAILABLE, message, status_code, request)

    @classmethod
    def warning(cls, message: str, data: dict[str, Any] | None = None) -> "PreflightResult":
        """
        A warning (not blocking).

        :param message:
        :param data:
        :return:
        """

        return cls(PREFLIGHT_WARNING, message, data=dict(data or {}))


@dataclasses.dataclass(frozen=True)
class PreflightCheck:  # pylint: disable= too-many-instance-attributes
    """
    One access check, run before a snapshot writes anything. stage "gate": run first, one at a time, a failure is reported
    alone; stage "lanes": run in parallel per lane after the gate. permission: the permission or role it needs; fix: one
    sentence telling how to fix a failure.
    """

    id: str
    area: str
    lane: str
    title: str
    run: Callable[[Any], PreflightResult]
    required: bool = True
    stage: str = "lanes"
    permission: str = ""
    fix: str = ""


@dataclasses.dataclass
class SnapshotOptionsBase:  # pylint: disable= too-many-instance-attributes
    """
    The generic options of a snapshot; a product's options extend them. Recorded in the manifest, a resumed snapshot reads
    them from there. A subclass lists its fields in POSITIVE_INTEGERS / POSITIVE_NUMBERS and checks the rest in
    validate_more.
    """

    POSITIVE_INTEGERS: ClassVar[tuple[str, ...]] = ("concurrency", "retry_attempts")
    POSITIVE_NUMBERS: ClassVar[tuple[str, ...]] = ("anchor_lag_minutes", "anchor_granularity_minutes", "request_timeout_seconds", "retry_max_seconds")

    anchor: str | int | None = None
    anchor_lag_minutes: float = 60
    anchor_granularity_minutes: float = 5
    concurrency: int = 4
    request_timeout_seconds: float = 60
    request_delay_seconds: float = 0
    max_runtime_seconds: float | None = None
    max_total_seconds: float | None = None
    retry_attempts: int = 2
    retry_max_seconds: float = 60
    context: dict[str, str] = dataclasses.field(default_factory=dict)

    def validate(self) -> None:
        """
        Raise ValueError on an invalid option.

        :return:
        """

        for name in self.POSITIVE_INTEGERS:
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        for name in self.POSITIVE_NUMBERS:
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive number, got {value!r}")
        for name in ("max_runtime_seconds", "max_total_seconds"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0):
                raise ValueError(f"{name} must be a positive number of seconds or None (no limit), got {value!r}")
        self.validate_more()
        if not isinstance(self.context, dict):
            raise ValueError("context must be a dict of strings")

    def validate_more(self) -> None:
        """
        A product's own checks, run after the generic numbers and before the context.

        :return:
        """

    @staticmethod
    def is_strings(value: Any) -> bool:
        """
        None or a list of non-empty strings.

        :param value:
        :return:
        """

        return value is None or (isinstance(value, list) and all(isinstance(item, str) and item for item in value))

    def to_dict(self) -> dict[str, Any]:
        """
        The options as a JSON dict.

        :return:
        """

        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "SnapshotOptionsBase":
        """
        Options from to_dict; unknown keys ignored.

        :param values:
        :return:
        """

        names = {field.name for field in dataclasses.fields(cls)}
        return cls(**{key: value for key, value in (values or {}).items() if key in names})


@dataclasses.dataclass
class CompareOptionsBase:  # pylint: disable= too-many-instance-attributes
    """
    How two snapshots are compared; a product's compare options extend them. ignore_paths are glob patterns over the
    finding paths; suppressions are finding ids; severity_overrides set a category's severity. A subclass lists its
    numbers in NON_NEGATIVE_NUMBERS.
    """

    NON_NEGATIVE_NUMBERS: ClassVar[tuple[str, ...]] = ("tolerance_relative", "tolerance_absolute")

    tolerance_relative: float = 1e-9
    tolerance_absolute: float = 1e-9
    mask: bool = True
    mask_patterns: list[str] = dataclasses.field(default_factory=list)
    ignore_paths: list[str] = dataclasses.field(default_factory=list)
    suppressions: list[str] = dataclasses.field(default_factory=list)
    severity_overrides: dict[str, str] = dataclasses.field(default_factory=dict)

    def validate(self, category_ids: Any = None) -> None:
        """
        Raise ValueError on an invalid option.

        :param category_ids: the provider's categories, for severity_overrides; None - not checked
        :return:
        """

        for name in self.NON_NEGATIVE_NUMBERS:
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a number >= 0, got {value!r}")
        unknown = {category: severity for category, severity in self.severity_overrides.items()
                   if (category_ids is not None and category not in category_ids) or severity not in SEVERITIES}
        if unknown:
            raise ValueError(f"Invalid severity_overrides {unknown}: categories of the table, severities {SEVERITIES}")

    def to_dict(self) -> dict[str, Any]:
        """
        The options as a JSON dict.

        :return:
        """

        return dataclasses.asdict(self)
