"""
Data of the OpenSearch AWS provider's comparisons and health checks: what an operation changes by itself (version-pair
rules), and how each CloudWatch AWS/ES metric is judged (which direction is worse, from how big a change, the levels
that are a problem now). Generic rules only: nothing names a version pair or a deployment; the specifics of an upgrade
are added to VERSION_PAIR_RULES from the release notes, never invented.
"""

import dataclasses
import re
from typing import Any

KINDS = ("engine_upgrade", "service_software_update", "configuration_change")

# Domain keys (dotted paths of the configuration, "Packages." and "Nodes." included) an operation of a kind changes by
# itself: their changes are expected_upgrade_change. The engine version has its own category.
EXPECTED_CHANGES_BY_KIND: dict[str, tuple[str, ...]] = {
    "engine_upgrade": ("ServiceSoftwareOptions.CurrentVersion",),
    "service_software_update": ("ServiceSoftwareOptions.CurrentVersion",),
    "configuration_change": (),
}
# ("<major>.<minor>" before, "<major>.<minor>" after) -> {"expected_changes": dotted key prefixes}, extended per upgrade
# from the release notes (an unknown pair has the generic expectations only).
VERSION_PAIR_RULES: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}

# DescribeDomainConfig parts compared otherwise or not at all: the engine version (its own category), the access policy
# (its own category), the latest change and the properties changing now (transient).
CONFIG_SKIPPED_OPTIONS = ("EngineVersion", "AccessPolicies", "ChangeProgressDetails", "ModifyingProperties")

ENGINE_VERSION_REGEX = re.compile(r"^\s*(?:(OpenSearch|Elasticsearch)_)?(\d+)\.(\d+)(?:\.(\d+))?\s*$", re.IGNORECASE)


def engine_version(text: Any) -> tuple[str, tuple[int, int, int]] | None:
    """
    An Amazon OpenSearch Service engine version.

    :param text: "OpenSearch_3.9", "Elasticsearch_7.10", or "3.9" / "3.9.0" (OpenSearch)
    :return: ("OpenSearch", (3, 9, 0)), None when it is not one
    """

    match = ENGINE_VERSION_REGEX.match(str(text or ""))
    if match is None:
        return None
    engine = "Elasticsearch" if (match.group(1) or "").lower() == "elasticsearch" else "OpenSearch"
    return engine, (int(match.group(2)), int(match.group(3)), int(match.group(4) or 0))


def same_engine_version(left: Any, right: Any) -> bool:
    """
    Whether two engine versions name the same engine and major.minor ("3.9" equals "OpenSearch_3.9").
    """

    first, second = engine_version(left), engine_version(right)
    return first is not None and second is not None and first[0] == second[0] and first[1][:2] == second[1][:2]


def expected_changes(kind: str | None, before_version: Any, after_version: Any) -> tuple[str, ...]:
    """
    The key prefixes an operation changes by itself: the kind's, and the version pair's when its rules exist.

    :param kind: KINDS, None - configuration_change
    :param before_version: engine versions of the two snapshots
    :param after_version:
    :return:
    """

    ret = EXPECTED_CHANGES_BY_KIND.get(kind or "configuration_change", ())
    before, after = engine_version(before_version), engine_version(after_version)
    if before is not None and after is not None:
        pair = (f"{before[1][0]}.{before[1][1]}", f"{after[1][0]}.{after[1][1]}")
        ret += VERSION_PAIR_RULES.get(pair, {}).get("expected_changes", ())
    return ret


def is_expected(key: str, prefixes: tuple[str, ...]) -> bool:
    """
    Whether a dotted key is one of the prefixes or below one.
    """

    return any(key == prefix or key.startswith(f"{prefix}.") for prefix in prefixes)


@dataclasses.dataclass(frozen=True)
class MetricRule:  # pylint: disable= too-many-instance-attributes
    """
    How a metric is judged. value: the summary statistic compared (Maximum, Minimum or Average of the per-period values).
    worse: "higher" or "lower". A change is reported when it is worse by more than absolute and, from a non-zero value,
    by more than relative (a fraction of the before value). status: a state metric (0 / 1, counts of bad things): any
    worsening is a regression. problem_above / problem_below: the levels of value that are a problem in one snapshot.
    cold_cache: freshly replaced nodes (an upgrade) make it worse for a while.
    """

    value: str
    worse: str
    relative: float = 0.0
    absolute: float = 0.0
    severity: str = "major"
    status: bool = False
    problem_above: float | None = None
    problem_below: float | None = None
    cold_cache: bool = False

    def worsening(self, before: float, after: float) -> bool:
        """
        Whether after is worse than before by more than the thresholds.
        """

        change = after - before if self.worse == "higher" else before - after
        if change <= self.absolute:
            return False
        return before == 0 or change > abs(before) * self.relative

    def problem(self, value: float) -> bool:
        """
        Whether a value is a problem now.
        """

        return (self.problem_above is not None and value > self.problem_above) or \
            (self.problem_below is not None and value < self.problem_below)


# The levels follow the alarms AWS recommends for OpenSearch Service domains where there is one; the change thresholds
# are generic. FreeStorageSpace is in MiB (the Minimum: the node with the least free space).
METRIC_RULES: dict[str, MetricRule] = {
    "ClusterStatus.red": MetricRule("Maximum", "higher", severity="critical", status=True, problem_above=0),
    "ClusterStatus.yellow": MetricRule("Maximum", "higher", status=True, problem_above=0),
    "ClusterStatus.green": MetricRule("Minimum", "lower", status=True, problem_below=1),
    "Nodes": MetricRule("Minimum", "lower", status=True),
    "Shards.unassigned": MetricRule("Maximum", "higher", status=True, problem_above=0),
    "ClusterIndexWritesBlocked": MetricRule("Maximum", "higher", severity="critical", status=True, problem_above=0),
    "AutomatedSnapshotFailure": MetricRule("Maximum", "higher", status=True, problem_above=0),
    "CPUUtilization": MetricRule("Maximum", "higher", relative=0.5, absolute=20, problem_above=80, cold_cache=True),
    "JVMMemoryPressure": MetricRule("Maximum", "higher", relative=0.25, absolute=15, problem_above=95, cold_cache=True),
    "OldGenJVMMemoryPressure": MetricRule("Maximum", "higher", relative=0.25, absolute=15, problem_above=80,
                                          cold_cache=True),
    "SysMemoryUtilization": MetricRule("Maximum", "higher", relative=0.25, absolute=15, severity="minor"),
    "FreeStorageSpace": MetricRule("Minimum", "lower", relative=0.2, problem_below=20480),
    "SearchRate": MetricRule("Average", "lower", relative=0.5, severity="minor"),
    "IndexingRate": MetricRule("Average", "lower", relative=0.5),
    "SearchLatency": MetricRule("Average", "higher", relative=0.5, absolute=5, cold_cache=True),
    "IndexingLatency": MetricRule("Average", "higher", relative=0.5, absolute=1, cold_cache=True),
    "ThreadpoolSearchRejected": MetricRule("Average", "higher", relative=0.5, problem_above=0),
    "ThreadpoolWriteRejected": MetricRule("Average", "higher", relative=0.5, problem_above=0),
    "4xx": MetricRule("Average", "higher", relative=1.0, absolute=10, severity="minor"),
    "5xx": MetricRule("Average", "higher", relative=0.5, absolute=10),
    "AlertingDegraded": MetricRule("Maximum", "higher", severity="critical", status=True, problem_above=0),
    "AlertingNodesNotOnSchedule": MetricRule("Maximum", "higher", severity="critical", status=True, problem_above=0),
    "AlertingScheduledJobEnabled": MetricRule("Minimum", "lower", severity="critical", status=True, problem_below=1),
    "AlertingIndexStatus.red": MetricRule("Maximum", "higher", severity="critical", status=True, problem_above=0),
}
