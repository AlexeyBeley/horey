"""
Human readable output of the snapshot health check and comparison: Markdown reports and headlines, one-line
sentences generated from the top findings without any language model, the same findings always give the same text.
"""

import json
from typing import Any

from horey.grafana_api.snapshot_findings import CLASSIFICATIONS, SEVERITIES, Finding, short_text

MAX_HEADLINES = 10
MAX_REPORT_OCCURRENCES = 20
UPGRADE_RISK_CATEGORIES = ("plugin_angular_or_deprecated", "panel_type_auto_migrated", "plugin_unsigned", "dashboard_old_schema", "plugin_incompatible")
CLASSIFICATION_SECTIONS = (("regression", "Regressions"), ("unknown", "Unexplained differences"),
                           ("expected_upgrade_change", "Expected upgrade changes"), ("environment_change", "Environment changes"),
                           ("improvement", "Improvements"), ("pre_existing", "Pre-existing problems (the same before and after)"))


def _occurrence_locations(finding: Finding) -> list[dict[str, Any]]:
    """
    The locations of a finding: its occurrences, else its own location.

    :param finding:
    :return:
    """

    if finding.occurrences:
        return [occurrence.get("location") or {} for occurrence in finding.occurrences.get("locations") or []]
    return [finding.location]


def _where(locations: list[dict[str, Any]]) -> str:
    """
    "'Dashboard Horey'" when every location is on one dashboard, else "<n> dashboards".

    :param locations:
    :return:
    """

    titles = sorted({str(location.get("dashboard_title") or location.get("dashboard_uid")) for location in locations if location.get("dashboard_uid")})
    if len(titles) == 1:
        return f"'{titles[0]}'"
    return f"{len(titles)} dashboards" if titles else "the server"


def _plural(count: int, word: str) -> str:
    """
    "1 panel", "2 panels".

    :param count:
    :param word:
    :return:
    """

    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _datasource_text(finding: Finding) -> str:
    """
    " (InfluxDB, ds-horey)" from the location, "" when unknown.

    :param finding:
    :return:
    """

    location = finding.location
    parts = [str(part) for part in (location.get("datasource_type"), location.get("datasource_uid")) if part]
    return f" ({', '.join(parts)})" if parts else ""


def headline(finding: Finding) -> str:
    """
    One sentence about a finding.

    :param finding:
    :return:
    """

    locations = _occurrence_locations(finding)
    count, where, message = len(locations), _where(locations), short_text(finding.message or "", 100)
    panels = len({(location.get("dashboard_uid"), location.get("panel_id")) for location in locations})
    sentences = {
        "no_data_new": f"{_plural(panels, 'panel')} on {where} lost data after the upgrade{_datasource_text(finding)}",
        "query_error_new": f"{_plural(panels, 'panel')} on {where} fail with a new query error{_datasource_text(finding)}: {message}",
        "capture_error_new": f"{_plural(panels, 'panel')} on {where} can no longer be captured: {message}",
        "live_data_stopped": f"Live data stopped on {_plural(panels, 'panel')} on {where}{_datasource_text(finding)}",
        "dashboard_missing": f"{_plural(count, 'dashboard')} missing after the upgrade: "
                             f"{', '.join(sorted(str(location.get('dashboard_title') or location.get('dashboard_uid')) for location in locations)[:5])}",
        "panel_missing": f"{_plural(panels, 'panel')} on {where} missing after the upgrade",
        "panel_plugin_missing": f"{_plural(panels, 'panel')} on {where} use the missing plugin {finding.location.get('plugin_id') or message}",
        "panel_type_changed": f"{_plural(panels, 'panel')} on {where} were migrated from {finding.before} to {finding.after}",
        "variable_now_invalid": f"{_plural(count, 'variable')} on {where} have a saved value that is no longer valid",
        "variable_resolution_error_new": f"{_plural(count, 'variable')} on {where} can no longer be resolved: {message}",
        "server_version_changed": f"Grafana changed from {finding.before} to {finding.after}",
    }
    return sentences.get(finding.category, finding.title)


def headlines(findings: list[Finding], limit: int = MAX_HEADLINES) -> list[str]:
    """
    Up to limit sentences from the top findings: problems (regressions, unexplained differences) first, then the
    rest, pre-existing problems and improvements left out.

    :param findings: sorted
    :param limit:
    :return:
    """

    selected = [finding for finding in findings if finding.classification in ("regression", "unknown")]
    selected += [finding for finding in findings if finding.classification in ("environment_change", "expected_upgrade_change") and finding.severity != "info"]
    selected += [finding for finding in findings if finding.category == "server_version_changed"]
    ret: list[str] = []
    for finding in selected:
        text = headline(finding)
        if text not in ret:
            ret.append(text)
        if len(ret) >= limit:
            break
    return ret


def _finding_markdown(finding: Finding) -> list[str]:
    """
    One finding as Markdown lines.

    :param finding:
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
    if finding.grafana_url:
        lines.append(f"- link: [open in Grafana]({finding.grafana_url})")
    if finding.hint:
        lines.append(f"- likely causes: {finding.hint}")
    for step in finding.next_steps[:3]:
        lines.append(f"- next step: `{step}`")
    if finding.occurrences:
        locations = finding.occurrences.get("locations") or []
        lines.append(f"- occurrences: {finding.occurrences.get('count', len(locations))}")
        for occurrence in locations[:MAX_REPORT_OCCURRENCES]:
            occurrence_location = occurrence.get("location") or {}
            text = ", ".join(f"{key}={value}" for key, value in occurrence_location.items() if key in ("dashboard_title", "panel_title", "panel_id", "ref_id", "variable"))
            url = occurrence.get("grafana_url")
            lines.append(f"  - {text}" + (f" ([link]({url}))" if url else ""))
        if len(locations) > MAX_REPORT_OCCURRENCES:
            lines.append(f"  - ... {len(locations) - MAX_REPORT_OCCURRENCES} more in findings.json")
    return lines + [""]


def _counts_table(counts: dict[str, Any]) -> list[str]:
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


def comparison_report(summary: dict[str, Any], findings: list[Finding]) -> str:
    """
    report.md of a comparison: the verdict first, headlines, regressions with links, the other classifications, the
    pre-existing problems in their own section, the parameters in an appendix.

    :param summary: the comparison summary
    :param findings: every finding, sorted
    :return:
    """

    inputs = summary.get("inputs") or {}
    before, after = inputs.get("before") or {}, inputs.get("after") or {}
    lines = [f"# Grafana snapshot comparison: {summary.get('verdict')}", "",
             f"Before: `{before.get('snapshot_id')}` (Grafana {before.get('grafana_version')}, {before.get('created')}). "
             f"After: `{after.get('snapshot_id')}` (Grafana {after.get('grafana_version')}, {after.get('created')}).", ""]
    for side, values in (("before", before), ("after", after)):
        if values.get("context"):
            lines += [f"Context {side}: " + ", ".join(f"{key}={value}" for key, value in sorted(values["context"].items())), ""]
    if summary.get("partial"):
        lines += ["**The comparison is partial**: see the warnings.", ""]
    if summary.get("headlines"):
        lines += ["## Headlines", ""] + [f"- {text}" for text in summary["headlines"]] + [""]
    lines += ["## Counts", ""] + _counts_table(summary.get("counts") or {})
    for classification, title in CLASSIFICATION_SECTIONS:
        section = [finding for finding in findings if finding.classification == classification]
        if section:
            lines += [f"## {title}", ""]
            for finding in section:
                lines += _finding_markdown(finding)
    if summary.get("warnings"):
        lines += ["## Warnings", ""] + [f"- {warning}" for warning in summary["warnings"]] + [""]
    lines += ["## Appendix: comparison parameters", "", "```json", _json(summary.get("parameters") or {}), "```", "",
              "Windows: " + _json(inputs.get("windows") or {}), ""]
    return "\n".join(lines)


def health_report(manifest: dict[str, Any], findings: list[Finding]) -> str:
    """
    report.md of a snapshot's health check: the problems that exist now, then the upgrade risks.

    :param manifest:
    :param findings:
    :return:
    """

    grafana = manifest.get("grafana") or {}
    lines = [f"# Grafana snapshot health: {manifest.get('snapshot_id')}", "",
             f"Label `{manifest.get('label')}`, Grafana {grafana.get('version')} ({grafana.get('edition')}), anchor {manifest.get('anchor')}, "
             f"status {manifest.get('status')}.", "", "Counts: " + _json(manifest.get("counts") or {}), ""]
    if manifest.get("context"):
        lines += ["Context: " + ", ".join(f"{key}={value}" for key, value in sorted(manifest["context"].items())), ""]
    problems = [finding for finding in findings if finding.category not in UPGRADE_RISK_CATEGORIES]
    risks = [finding for finding in findings if finding.category in UPGRADE_RISK_CATEGORIES]
    lines += ["## Problems that exist now", ""]
    for finding in problems:
        lines += _finding_markdown(finding)
    if not problems:
        lines += ["None.", ""]
    lines += ["## Upgrade risks", ""]
    for finding in risks:
        lines += _finding_markdown(finding)
    if not risks:
        lines += ["None.", ""]
    return "\n".join(lines)


def _json(value: Any) -> str:
    """
    Indented JSON for the reports.

    :param value:
    :return:
    """

    return json.dumps(value, indent=1, sort_keys=True, default=str, ensure_ascii=False)
