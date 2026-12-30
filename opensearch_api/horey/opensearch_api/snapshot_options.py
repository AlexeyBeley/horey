"""
The options of an OpenSearch REST snapshot and the profile they carry. The profile is the target's data (supplied by
the target configuration file, never a horey default): which indices hold the data, its timestamp and fingerprint
fields, the job id field, the known oddities, the live check window and the thresholds. Recorded in the manifest, a
resumed or replayed snapshot reads them from there.
"""

import dataclasses
from typing import Any, ClassVar

from horey.opensearch_api.snapshot_rules import KINDS, parse_opensearch_version
from horey.snapshot_contract.model import SnapshotOptionsBase

# Generic defaults of the thresholds a profile may override.
DEFAULT_THRESHOLDS: dict[str, float] = {
    # relative count difference tolerated on the anchor's own (open) day: late data
    "late_data_tolerance": 0.01,
    # a query is slower when took grew by this factor and by more than latency_absolute_ms
    "latency_ratio": 2.0, "latency_absolute_ms": 200,
    # a search above this took makes the capture slow down
    "slow_took_ms": 5000,
    # terms sizes of the data fingerprints
    "fingerprint_terms_size": 20, "top_job_ids": 10,
}
DEFAULT_LIVE_CHECK = {"window_minutes": 15, "lag_minutes": 2}


@dataclasses.dataclass
class SnapshotProfile:  # pylint: disable= too-many-instance-attributes
    """
    A target's profile. index_patterns: the data indices (wildcards); timestamp_field: their time field (the data
    fingerprints need it); fingerprint_fields: fields counted per value per day; job_id_field: a field whose distinct
    values and top values are recorded; known_oddities: index patterns whose problems exist on purpose (pre_existing);
    live_check: {"window_minutes", "lag_minutes"}; thresholds: DEFAULT_THRESHOLDS overrides.
    """

    index_patterns: list[str] = dataclasses.field(default_factory=list)
    timestamp_field: str | None = None
    fingerprint_fields: list[str] = dataclasses.field(default_factory=list)
    job_id_field: str | None = None
    known_oddities: list[str] = dataclasses.field(default_factory=list)
    live_check: dict[str, int] = dataclasses.field(default_factory=dict)
    thresholds: dict[str, float] = dataclasses.field(default_factory=dict)

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "SnapshotProfile":
        """
        A profile from the target file; unknown keys are refused (a typo would silently change the snapshot).

        :param values:
        :return:
        :raises ValueError:
        """

        values = dict(values or {})
        names = {field.name for field in dataclasses.fields(cls)}
        unknown = sorted(set(values) - names)
        if unknown:
            raise ValueError(f"Unknown profile keys: {', '.join(unknown)} (known: {', '.join(sorted(names))})")
        profile = cls(**values)
        profile.validate()
        return profile

    def validate(self) -> None:
        """
        Raise ValueError on an invalid profile.

        :return:
        """

        for name in ("index_patterns", "fingerprint_fields", "known_oddities"):
            value = getattr(self, name)
            if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
                raise ValueError(f"profile {name} must be a list of non-empty strings, got {value!r}")
        for name in ("timestamp_field", "job_id_field"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"profile {name} must be a field name, got {value!r}")
        if (self.fingerprint_fields or self.job_id_field) and not self.timestamp_field:
            raise ValueError("profile fingerprint_fields and job_id_field need timestamp_field")
        unknown = sorted(set(self.live_check) - set(DEFAULT_LIVE_CHECK)) + sorted(set(self.thresholds) - set(DEFAULT_THRESHOLDS))
        if unknown:
            raise ValueError(f"Unknown profile live_check / thresholds keys: {', '.join(unknown)}")
        live = self.live_window_minutes
        if not 0 <= live[1] < live[0]:
            raise ValueError(f"profile live_check needs 0 <= lag_minutes < window_minutes, got {self.live_check!r}")
        if any(not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0 for value in self.thresholds.values()):
            raise ValueError(f"profile thresholds must be non-negative numbers, got {self.thresholds!r}")

    @property
    def live_window_minutes(self) -> tuple[int, int]:
        """
        (window_minutes, lag_minutes) of the live check.
        """

        live = {**DEFAULT_LIVE_CHECK, **self.live_check}
        return int(live["window_minutes"]), int(live["lag_minutes"])

    def threshold(self, name: str) -> float:
        """
        A threshold: the profile's, else DEFAULT_THRESHOLDS'.
        """

        return float(self.thresholds.get(name, DEFAULT_THRESHOLDS[name]))

    def to_dict(self) -> dict[str, Any]:
        """
        The profile as a JSON dict.

        :return:
        """

        return dataclasses.asdict(self)


@dataclasses.dataclass
class OpenSearchSnapshotOptions(SnapshotOptionsBase):  # pylint: disable= too-many-instance-attributes
    """
    The options of an OpenSearch REST snapshot (the generic ones are SnapshotOptionsBase's; concurrency 2, 30 s per
    request and 50 s per call by default: the load safeguards of a production cluster).

    index_include / index_exclude: index patterns of the data sections, None - the profile's index_patterns.
    data_window_days: the data fingerprints cover the days before the anchor (1 for a trial). include_data: the data
    sections (fingerprints, monitor replays, live check). profile: SnapshotProfile.to_dict(). target_version / kind:
    the upgrade the comparison expects. allow_unsupported_version: snapshot an OpenSearch older than
    MIN_OPENSEARCH_VERSION. allow_yellow_cluster: run the data sections on a yellow cluster (never on a red one).
    """

    POSITIVE_INTEGERS: ClassVar[tuple[str, ...]] = (*SnapshotOptionsBase.POSITIVE_INTEGERS, "data_window_days")
    MAX_DATA_WINDOW_DAYS: ClassVar[int] = 31

    concurrency: int = 2
    request_timeout_seconds: float = 30
    max_runtime_seconds: float | None = 50
    index_include: list[str] | None = None
    index_exclude: list[str] | None = None
    data_window_days: int = 7
    include_data: bool = True
    profile: dict[str, Any] = dataclasses.field(default_factory=dict)
    target_version: str | None = None
    kind: str = "engine_upgrade"
    allow_unsupported_version: bool = False
    allow_yellow_cluster: bool = False

    def validate_more(self) -> None:
        """
        The window, the index patterns, the kind, the target version and the profile.

        :return:
        """

        if self.data_window_days > self.MAX_DATA_WINDOW_DAYS:
            raise ValueError(f"data_window_days must be at most {self.MAX_DATA_WINDOW_DAYS}, got {self.data_window_days}")
        if not self.is_strings(self.index_include) or not self.is_strings(self.index_exclude):
            raise ValueError("index_include and index_exclude must be lists of index patterns or None")
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}, got {self.kind!r}")
        if self.target_version is not None and parse_opensearch_version(self.target_version) is None:
            raise ValueError(f"target_version must be a version such as 3.9 or 3.9.0, got {self.target_version!r}")
        for name in ("include_data", "allow_unsupported_version", "allow_yellow_cluster"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be true or false")
        if not isinstance(self.profile, dict):
            raise ValueError("profile must be a dict")
        SnapshotProfile.from_dict(self.profile)

    @property
    def snapshot_profile(self) -> SnapshotProfile:
        """
        The profile, typed.
        """

        return SnapshotProfile.from_dict(self.profile)

    @property
    def data_patterns(self) -> list[str]:
        """
        The index patterns of the data sections.
        """

        return list(self.index_include) if self.index_include is not None else list(self.snapshot_profile.index_patterns)
