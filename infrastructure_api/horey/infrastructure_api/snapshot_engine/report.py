"""
Human readable output of the snapshot health check and comparison: Markdown reports and headlines, one-line sentences
generated from the top findings without any language model, the same findings always give the same text. The product
parts (titles, per category sentences, upgrade risks, links) come from the provider's ReportProfile.
"""

import json
from typing import Any

from horey.snapshot_contract.findings import Finding, short_text
from horey.snapshot_contract.model import CLASSIFICATIONS, SEVERITIES, ReportProfile

MAX_HEADLINES = 10
MAX_REPORT_OCCURRENCES = 20
CLASSIFICATION_SECTIONS = (("regression", "Regressions"), ("unknown", "Unexplained differences"),
                           ("expected_upgrade_change", "Expected upgrade changes"), ("environment_change", "Environment changes"),
                           ("improvement", "Improvements"), ("pre_existing", "Pre-existing problems (the same before and after)"))


def headline(finding: Finding, profile: ReportProfile) -> str:
    """
    One sentence about a finding: the profile's sentence for its category, else its title.

    :param finding:
    :param profile:
    :return:
    """

    return (profile.headline(finding) if profile.headline is not None else None) or finding.title


def headlines(findings: list[Finding], profile: ReportProfile, limit: int = MAX_HEADLINES) -> list[str]:
    """
    Up to limit sentences from the top findings: problems (regressions, unexplained differences) first, then the rest,
    pre-existing problems and improvements left out; the profile's always_headline_categories last.

    :param findings: sorted
    :param profile:
    :param limit:
    :return:
    """

    selected = [finding for finding in findings if finding.classification in ("regression", "unknown")]
    selected += [finding for finding in findings if finding.classification in ("environment_change", "expected_upgrade_change") and finding.severity != "info"]
    selected += [finding for finding in findings if finding.category in profile.always_headline_categories]
    ret: list[str] = []
    for finding in selected:
        text = headline(finding, profile)
        if text not in ret:
            ret.append(text)
        if len(ret) >= limit:
            break
    return ret


def finding_markdown(finding: Finding, profile: ReportProfile) -> list[str]:
    """
    One finding as Markdown lines.

    :param finding:
    :param profile:
    :return:
    """

    lines = [f"### [{finding.severity}] {finding.title}", "", f"- id: `{finding.id}`, category `{finding.category}`, {finding.classification}"]
    location = ", ".join(f"{key}={value}" for key, value in finding.location.items())
    if location:
        lines.append(f"- location: {location}")
    for key in ("before", "after"):
        value = getattr(finding, key)
        if value not in (None, "", [], {}):
            lines.append(f"- {key}: `{short_text(value, 300)}`")
    if finding.url:
        lines.append(f"- link: [{profile.link_text}]({finding.url})")
    if finding.hint:
        lines.append(f"- likely causes: {finding.hint}")
    for step in finding.next_steps[:3]:
        lines.append(f"- next step: `{step}`")
    if finding.occurrences:
        locations = finding.occurrences.get("locations") or []
        lines.append(f"- occurrences: {finding.occurrences.get('count', len(locations))}")
        for occurrence in locations[:MAX_REPORT_OCCURRENCES]:
            occurrence_location = occurrence.get("location") or {}
            text = ", ".join(f"{key}={value}" for key, value in occurrence_location.items() if key in profile.occurrence_keys)
            url = occurrence.get(finding.url_key)
            lines.append(f"  - {text}" + (f" ([link]({url}))" if url else ""))
        if len(locations) > MAX_REPORT_OCCURRENCES:
            lines.append(f"  - ... {len(locations) - MAX_REPORT_OCCURRENCES} more in findings.json")
    return lines + [""]


def counts_table(counts: dict[str, Any]) -> list[str]:
    """
    Counts by classification and severity as a Markdown table.

    :param counts:
    :return:
    """

    matrix = counts.get("by_classification_and_severity") or {}
    lines = ["| classification | " + " | ".join(SEVERITIES) + " |", "|---|" + "---|" * len(SEVERITIES)]
    for classification in CLASSIFICATIONS:
        if classification in matrix:
            lines.append(f"| {classification} | " + " | ".join(str(matrix[classification].get(severity, 0)) for severity in SEVERITIES) + " |")
    return lines + [""]


def comparison_report(summary: dict[str, Any], findings: list[Finding], profile: ReportProfile) -> str:
    """
    report.md of a comparison: the verdict first, headlines, regressions with links, the other classifications, the
    pre-existing problems in their own section, the parameters in an appendix.

    :param summary: the comparison summary
    :param findings: every finding, sorted
    :param profile:
    :return:
    """

    inputs = summary.get("inputs") or {}
    before, after = inputs.get("before") or {}, inputs.get("after") or {}
    lines = [f"# {profile.title} snapshot comparison: {summary.get('verdict')}", ""] + profile.comparison_sides(summary)
    for side, values in (("before", before), ("after", after)):
        if values.get("context"):
            lines += [f"Context {side}: " + ", ".join(f"{key}={value}" for key, value in sorted(values["context"].items())), ""]
    if summary.get("partial"):
        lines += ["**The comparison is partial**: see the warnings.", ""]
    if summary.get("headlines"):
        lines += ["## Headlines", ""] + [f"- {text}" for text in summary["headlines"]] + [""]
    lines += ["## Counts", ""] + counts_table(summary.get("counts") or {})
    for classification, title in CLASSIFICATION_SECTIONS:
        section = [finding for finding in findings if finding.classification == classification]
        if section:
            lines += [f"## {title}", ""]
            for finding in section:
                lines += finding_markdown(finding, profile)
    if summary.get("warnings"):
        lines += ["## Warnings", ""] + [f"- {warning}" for warning in summary["warnings"]] + [""]
    lines += ["## Appendix: comparison parameters", "", "```json", report_json(summary.get("parameters") or {}), "```", "",
              "Windows: " + report_json(inputs.get("windows") or {}), ""]
    return "\n".join(lines)


def health_report(manifest: dict[str, Any], findings: list[Finding], profile: ReportProfile) -> str:
    """
    report.md of a snapshot's health check: the problems that exist now, then the upgrade risks.

    :param manifest:
    :param findings:
    :param profile:
    :return:
    """

    lines = [f"# {profile.title} snapshot health: {manifest.get('snapshot_id')}", ""] + profile.health_header(manifest)
    lines += ["Counts: " + report_json(manifest.get("counts") or {}), ""]
    if manifest.get("context"):
        lines += ["Context: " + ", ".join(f"{key}={value}" for key, value in sorted(manifest["context"].items())), ""]
    problems = [finding for finding in findings if finding.category not in profile.upgrade_risk_categories]
    risks = [finding for finding in findings if finding.category in profile.upgrade_risk_categories]
    lines += ["## Problems that exist now", ""]
    for finding in problems:
        lines += finding_markdown(finding, profile)
    if not problems:
        lines += ["None.", ""]
    lines += ["## Upgrade risks", ""]
    for finding in risks:
        lines += finding_markdown(finding, profile)
    if not risks:
        lines += ["None.", ""]
    return "\n".join(lines)


def report_json(value: Any) -> str:
    """
    Indented JSON for the reports.

    :param value:
    :return:
    """

    return json.dumps(value, indent=1, sort_keys=True, default=str, ensure_ascii=False)
