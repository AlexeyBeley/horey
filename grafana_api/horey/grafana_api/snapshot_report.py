"""
The Grafana parts of the snapshot reports: titles, the one-line sentences of the top Grafana findings and the upgrade
risks (GRAFANA_REPORT_PROFILE). The reports themselves moved to the snapshot engine
(horey.infrastructure_api.snapshot_engine.report); their names stay importable from here.

TEMP: imports the engine while the snapshot code moves (allowed by tests/test_snapshot_boundaries.py).
"""

from typing import Any

from horey.infrastructure_api.snapshot_engine import report as engine_report
from horey.infrastructure_api.snapshot_engine.report import CLASSIFICATION_SECTIONS, MAX_HEADLINES, MAX_REPORT_OCCURRENCES  # pylint: disable= unused-import
from horey.snapshot_contract.findings import Finding, occurrence_locations, plural, short_text
from horey.snapshot_contract.model import ReportProfile

UPGRADE_RISK_CATEGORIES = ("plugin_angular_or_deprecated", "panel_type_auto_migrated", "plugin_unsigned", "dashboard_old_schema", "plugin_incompatible")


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


def _datasource_text(finding: Finding) -> str:
    """
    " (InfluxDB, ds-horey)" from the location, "" when unknown.

    :param finding:
    :return:
    """

    location = finding.location
    parts = [str(part) for part in (location.get("datasource_type"), location.get("datasource_uid")) if part]
    return f" ({', '.join(parts)})" if parts else ""


def grafana_headline(finding: Finding) -> str | None:
    """
    One sentence about a Grafana finding of the main categories, None for the others (their title is used).

    :param finding:
    :return:
    """

    locations = occurrence_locations(finding)
    count, where, message = len(locations), _where(locations), short_text(finding.message or "", 100)
    panels = len({(location.get("dashboard_uid"), location.get("panel_id")) for location in locations})
    sentences = {
        "no_data_new": f"{plural(panels, 'panel')} on {where} lost data after the upgrade{_datasource_text(finding)}",
        "query_error_new": f"{plural(panels, 'panel')} on {where} fail with a new query error{_datasource_text(finding)}: {message}",
        "capture_error_new": f"{plural(panels, 'panel')} on {where} can no longer be captured: {message}",
        "live_data_stopped": f"Live data stopped on {plural(panels, 'panel')} on {where}{_datasource_text(finding)}",
        "dashboard_missing": f"{plural(count, 'dashboard')} missing after the upgrade: "
                             f"{', '.join(sorted(str(location.get('dashboard_title') or location.get('dashboard_uid')) for location in locations)[:5])}",
        "panel_missing": f"{plural(panels, 'panel')} on {where} missing after the upgrade",
        "panel_plugin_missing": f"{plural(panels, 'panel')} on {where} use the missing plugin {finding.location.get('plugin_id') or message}",
        "panel_type_changed": f"{plural(panels, 'panel')} on {where} were migrated from {finding.before} to {finding.after}",
        "variable_now_invalid": f"{plural(count, 'variable')} on {where} have a saved value that is no longer valid",
        "variable_resolution_error_new": f"{plural(count, 'variable')} on {where} can no longer be resolved: {message}",
        "server_version_changed": f"Grafana changed from {finding.before} to {finding.after}",
    }
    return sentences.get(finding.category)


def comparison_sides(summary: dict[str, Any]) -> list[str]:
    """
    The before and after Grafana snapshots of a comparison report.

    :param summary:
    :return:
    """

    inputs = summary.get("inputs") or {}
    before, after = inputs.get("before") or {}, inputs.get("after") or {}
    return [f"Before: `{before.get('snapshot_id')}` (Grafana {before.get('grafana_version')}, {before.get('created')}). "
            f"After: `{after.get('snapshot_id')}` (Grafana {after.get('grafana_version')}, {after.get('created')}).", ""]


def health_header(manifest: dict[str, Any]) -> list[str]:
    """
    The Grafana snapshot under a health report's title.

    :param manifest:
    :return:
    """

    grafana = manifest.get("grafana") or {}
    return [f"Label `{manifest.get('label')}`, Grafana {grafana.get('version')} ({grafana.get('edition')}), anchor {manifest.get('anchor')}, "
            f"status {manifest.get('status')}.", ""]


GRAFANA_REPORT_PROFILE = ReportProfile(title="Grafana", upgrade_risk_categories=UPGRADE_RISK_CATEGORIES, headline=grafana_headline,
                                       always_headline_categories=("server_version_changed",), comparison_sides=comparison_sides,
                                       health_header=health_header, link_text="open in Grafana",
                                       occurrence_keys=("dashboard_title", "panel_title", "panel_id", "ref_id", "variable"))


def headline(finding: Finding) -> str:
    """
    One sentence about a finding.

    :param finding:
    :return:
    """

    return engine_report.headline(finding, GRAFANA_REPORT_PROFILE)


def headlines(findings: list[Finding], limit: int = MAX_HEADLINES) -> list[str]:
    """
    Up to limit sentences from the top findings, see the engine's headlines.

    :param findings: sorted
    :param limit:
    :return:
    """

    return engine_report.headlines(findings, GRAFANA_REPORT_PROFILE, limit)


def comparison_report(summary: dict[str, Any], findings: list[Finding]) -> str:
    """
    report.md of a comparison.

    :param summary: the comparison summary
    :param findings: every finding, sorted
    :return:
    """

    return engine_report.comparison_report(summary, findings, GRAFANA_REPORT_PROFILE)


def health_report(manifest: dict[str, Any], findings: list[Finding]) -> str:
    """
    report.md of a snapshot's health check: the problems that exist now, then the upgrade risks.

    :param manifest:
    :param findings:
    :return:
    """

    return engine_report.health_report(manifest, findings, GRAFANA_REPORT_PROFILE)
