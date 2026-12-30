"""
What the engine does with a run's findings: group identical ones, compute their ids, order them, count them, judge the
comparison (PASS, WARN, FAIL) and filter them for the outputs. The finding model and the catalog that makes findings of
a product's categories are horey.snapshot_contract.findings.
"""

import dataclasses
from typing import Any, Iterable

from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.model import CLASSIFICATIONS, PROBLEM_CLASSIFICATIONS, SEVERITIES


def sort_key(finding: Finding) -> tuple[Any, ...]:
    """
    Severity, then classification (regression, unknown, environment_change, expected_upgrade_change, pre_existing,
    improvement), then the product's location order, the category and the id.

    :param finding:
    :return:
    """

    location_key = finding.settings.location_sort_key(finding.location) if finding.settings is not None else ()
    return (SEVERITIES.index(finding.severity) if finding.severity in SEVERITIES else 9,
            CLASSIFICATIONS.index(finding.classification) if finding.classification in CLASSIFICATIONS else 9,
            *location_key, finding.category, finding.id)


def group_findings(findings: list[Finding]) -> list[Finding]:
    """
    Identical findings (same category, masked message and classification) at several locations collapse into one,
    with every location in occurrences and the highest severity of its members.

    :param findings:
    :return:
    """

    groups: dict[tuple[str, str, str], list[Finding]] = {}
    for finding in findings:
        groups.setdefault((finding.category, finding.classification, finding.message), []).append(finding)
    ret = []
    for members in groups.values():
        if len(members) == 1:
            ret.append(members[0])
            continue
        members.sort(key=sort_key)
        first = members[0]
        common = {key: value for key, value in first.location.items() if all(member.location.get(key) == value for member in members)}
        severity = min((member.severity for member in members), key=SEVERITIES.index)
        grouped = dataclasses.replace(first, severity=severity, location=common, title=f"{first.title} (and {len(members) - 1} more)",
                                      occurrences={"count": len(members), "locations": [
                                          {"location": member.location, "before": member.before, "after": member.after,
                                           "details": member.details, "evidence": member.evidence, member.url_key: member.url,
                                           "severity": member.severity} for member in members]})
        ret.append(grouped)
    return ret


def finalize_findings(findings: list[Finding]) -> list[Finding]:
    """
    Group, compute the ids, sort.

    :param findings:
    :return:
    """

    grouped = group_findings(findings)
    for finding in grouped:
        finding.compute_id()
    return sorted(grouped, key=sort_key)


def count_findings(findings: list[Finding]) -> dict[str, Any]:
    """
    Counts by severity, by classification and by both.

    :param findings:
    :return:
    """

    by_severity = {severity: 0 for severity in SEVERITIES}
    by_classification: dict[str, int] = {}
    matrix: dict[str, dict[str, int]] = {}
    for finding in findings:
        by_severity[finding.severity] = by_severity.get(finding.severity, 0) + 1
        by_classification[finding.classification] = by_classification.get(finding.classification, 0) + 1
        row = matrix.setdefault(finding.classification, {})
        row[finding.severity] = row.get(finding.severity, 0) + 1
    return {"total": len(findings), "by_severity": by_severity, "by_classification": by_classification, "by_classification_and_severity": matrix}


def verdict(findings: list[Finding], partial: bool) -> str:
    """
    FAIL: any critical regression or critical unknown. WARN: any major regression or major unknown, or a partial
    comparison. PASS otherwise.

    :param findings:
    :param partial:
    :return:
    """

    problems = [finding for finding in findings if finding.classification in PROBLEM_CLASSIFICATIONS]
    if any(finding.severity == "critical" for finding in problems):
        return "FAIL"
    if partial or any(finding.severity == "major" for finding in problems):
        return "WARN"
    return "PASS"


def _matches_location(finding: Finding, location_filter: dict[str, Any]) -> bool:
    """
    Whether a finding (or one of its occurrences) is at every key / value of the filter.

    :param finding:
    :param location_filter:
    :return:
    """

    locations = [finding.location] + [(occurrence.get("location") or {}) for occurrence in (finding.occurrences or {}).get("locations") or []]
    return any(all(location.get(key) == value for key, value in location_filter.items()) for location in locations)


def filter_findings(findings: list[Finding], min_severity: str = "info", classifications: list[str] | None = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                    categories: list[str] | None = None, location_filter: dict[str, Any] | None = None,
                    category_ids: Iterable[str] | None = None) -> list[Finding]:
    """
    The findings at or above min_severity, of the classifications and categories (None - all), at a location.

    :param findings:
    :param min_severity:
    :param classifications:
    :param categories:
    :param location_filter: e.g. {"dashboard_uid": "dashboard-horey"}: the finding or one of its occurrences is there
    :param category_ids: the product's categories, to reject unknown ones; None - not checked
    :return:
    """

    if min_severity not in SEVERITIES:
        raise ValueError(f"min_severity must be one of {SEVERITIES}, got {min_severity!r}")
    checks = [("classifications", classifications, CLASSIFICATIONS)]
    if category_ids is not None:
        checks.append(("categories", categories, tuple(category_ids)))
    for name, values, allowed in checks:
        unknown = [value for value in values or [] if value not in allowed]
        if unknown:
            raise ValueError(f"Unknown {name} {unknown}: expected some of {list(allowed)}")
    limit = SEVERITIES.index(min_severity)
    ret = []
    for finding in findings:
        if SEVERITIES.index(finding.severity) > limit:
            continue
        if classifications is not None and finding.classification not in classifications:
            continue
        if categories is not None and finding.category not in categories:
            continue
        if location_filter and not _matches_location(finding, location_filter):
            continue
        ret.append(finding)
    return ret
