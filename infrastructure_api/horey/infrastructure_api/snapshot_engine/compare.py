"""
Comparison of two snapshots, normally the baseline taken before an upgrade and a replay taken after it: the provider's
areas produce findings (horey.snapshot_contract), the engine checks the inputs, applies ignore rules, severity overrides
and suppressions, groups, orders and judges them (PASS, WARN, FAIL) and writes the files.

Files: <root>/comparisons/<before id>__<after id>/findings.json (every finding, full), summary.json (verdict, counts,
headlines, the top findings, the inputs, warnings) and report.md.
"""

import dataclasses
import fnmatch
import json
from typing import Any

from horey.h_logger import get_logger
from horey.snapshot_contract.diff import MAX_DIFF_CHANGES, changes_message, json_diff, values_equal  # pylint: disable= unused-import
from horey.snapshot_contract.findings import Finding
from horey.snapshot_contract.model import CompareOptionsBase
from horey.snapshot_contract.sanitize import mask_volatile

from horey.infrastructure_api.snapshot_engine.findings import count_findings, finalize_findings, verdict
from horey.infrastructure_api.snapshot_engine.health import SnapshotView, catalog_of
from horey.infrastructure_api.snapshot_engine.report import comparison_report, headlines
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage, dumps

logger = get_logger()

MAX_TOP_FINDINGS = 20
COMPARISON_FILES = ("findings.json", "summary.json", "report.md")


class SnapshotFormatError(ValueError):
    """
    A snapshot of an incompatible format version.
    """


@dataclasses.dataclass
class Comparison:  # pylint: disable= too-many-instance-attributes
    """
    The result of a comparison.
    """

    id: str
    verdict: str
    findings: list[Finding]
    summary: dict[str, Any]
    paths: dict[str, str]
    warnings: list[str]
    partial: bool


def check_format(manifest: dict[str, Any], provider: Any) -> None:
    """
    Refuse a snapshot of another major format version than the provider's; earlier minor versions are supported.

    :param manifest:
    :param provider: a SnapshotProviderDescriptor
    :return:
    """

    version = str(manifest.get("format_version") or "0.0.0")
    major = str(provider.format_version).split(".", maxsplit=1)[0]
    if version.split(".", maxsplit=1)[0] != major:
        raise SnapshotFormatError(f"Snapshot {manifest.get('snapshot_id')} has format version {version}, this {provider.tool_label} reads "
                                  f"{major}.x: take the snapshots again with the same {provider.tool_label} version")


class SnapshotComparator:
    """
    Compares two snapshots of a product's storage.
    """

    def __init__(self, storage: SnapshotStorage, provider: Any) -> None:
        """
        :param storage:
        :param provider: a SnapshotProviderDescriptor (offline)
        """

        self.storage = storage
        self.provider = provider

    def compare(self, before_id: str, after_id: str, options: CompareOptionsBase | None = None) -> Comparison:
        """
        Compare two snapshots and write the comparison files (overwriting an earlier comparison of the pair). The same pair
        compared again gives the same findings with the same ids.

        :param before_id: normally the baseline
        :param after_id: normally a replay of it (baseline_id=before_id)
        :param options: default: the provider's compare options
        :return:
        """

        options = options or self.provider.make_compare_options()
        options.validate(tuple(self.provider.categories))
        before = self.storage.load_manifest(before_id, "before snapshot")
        after = self.storage.load_manifest(after_id, "after snapshot")
        for manifest in (before, after):
            check_format(manifest, self.provider)
        comparison = ComparisonRun(self.storage, self.provider, before, after, options).execute()
        logger.info(f"Compared {before_id} with {after_id}: {comparison.verdict}, {len(comparison.findings)} findings")
        return comparison

    def load(self, comparison_id: str) -> Comparison:
        """
        A stored comparison.

        :param comparison_id: <before id>__<after id>
        :return:
        """

        summary = json.loads(self.storage.read_comparison_file(comparison_id, "summary.json"))
        settings = self.provider.finding_settings
        findings = [Finding.from_dict(item, settings) for item in json.loads(self.storage.read_comparison_file(comparison_id, "findings.json")).get("findings") or []]
        path = self.storage.comparison_path(comparison_id)
        return Comparison(comparison_id, summary["verdict"], findings, summary, {name: str(path / name) for name in COMPARISON_FILES},
                          summary.get("warnings") or [], bool(summary.get("partial")))


class ComparisonRun:  # pylint: disable= too-many-instance-attributes
    """
    One comparison (horey.snapshot_contract's CompareContext).
    """

    def __init__(self, storage: SnapshotStorage, provider: Any, before: dict[str, Any], after: dict[str, Any], options: CompareOptionsBase) -> None:  # pylint: disable= too-many-arguments, too-many-positional-arguments
        self.storage = storage
        self.provider = provider
        self.options = options
        self.catalog = catalog_of(provider)
        self.before = SnapshotView(storage, before["snapshot_id"], before)
        self.after = SnapshotView(storage, after["snapshot_id"], after)
        self.findings: list[Finding] = []
        self.warnings: list[str] = []
        self.partial = False
        self.baseline_matches = after.get("baseline_snapshot_id") == before.get("snapshot_id")
        self.state: dict[str, Any] = {}

    def both_have(self, relative_path: str) -> bool:
        """
        Whether both snapshots captured a file without a capture error: what an incomplete snapshot did not capture is not
        compared.

        :param relative_path:
        :return:
        """

        documents = [view.read(relative_path) for view in (self.before, self.after)]
        return all(isinstance(document, dict) and not document.get("capture_error") for document in documents)

    def mask(self, text: Any) -> str:
        """
        A text as compared: volatile values masked (unless masking is off).

        :param text:
        :return:
        """

        return mask_volatile(text, self.options.mask_patterns) if self.options.mask else str(text or "")

    def new_finding(self, category: str, location: dict[str, Any], conditions: Any = (), **fields: Any) -> Finding:
        """
        A finding of the provider's catalog (not kept: see add).

        :param category:
        :param location:
        :param conditions:
        :param fields:
        :return:
        """

        return self.catalog.new_finding(category, location, conditions, **fields)

    def add(self, finding: Finding) -> Finding:
        """
        Keep a finding.

        :param finding:
        :return:
        """

        self.findings.append(finding)
        return finding

    def evidence(self, before_path: str, after_path: str, pointer: str) -> list[dict[str, Any]]:
        """
        Evidence on both sides.

        :param before_path:
        :param after_path:
        :param pointer:
        :return:
        """

        return [{"side": "before", "snapshot_id": self.before.id, "path": before_path, "pointer": pointer},
                {"side": "after", "snapshot_id": self.after.id, "path": after_path, "pointer": pointer}]

    # The run.

    def execute(self) -> Comparison:
        """
        Check the inputs, run the provider's areas, apply ignore rules, severity overrides and suppressions, group, write.

        :return:
        """

        self.check_inputs()
        for area in self.provider.compare_areas(self):
            area.run(self)
        raw = [finding for finding in self.findings if not self.ignored(finding)]
        for finding in raw:
            if finding.category in self.options.severity_overrides:
                finding.severity = self.options.severity_overrides[finding.category]
        findings = finalize_findings(raw)
        suppressed = [finding.id for finding in findings if finding.id in set(self.options.suppressions)]
        findings = [finding for finding in findings if finding.id not in set(self.options.suppressions)]
        return self.write(findings, suppressed)

    def check_inputs(self) -> None:
        """
        Both complete, the same server, the after snapshot a replay of the before one, the same tool version, the files
        unchanged.

        :return:
        """

        for side, view in (("before", self.before), ("after", self.after)):
            if view.manifest.get("status") != "complete":
                self.partial = True
                self.warnings.append(f"The {side} snapshot {view.id} is {view.manifest.get('status')}: the comparison is partial")
            elif view.manifest.get("files"):
                problems = self.storage.verify(view.id, view.manifest)
                if problems:
                    self.partial = True
                    self.warnings.append(f"The {side} snapshot {view.id} has corrupted or modified files: {problems[:10]}")
        if self.before.manifest.get("server_key") != self.after.manifest.get("server_key"):
            self.warnings.append(f"The snapshots are of different servers: {self.before.manifest.get('server_key')} and "
                                 f"{self.after.manifest.get('server_key')}")
        if not self.baseline_matches:
            self.warnings.append(f"The after snapshot is not a replay of the before one (its baseline is {self.after.manifest.get('baseline_snapshot_id')}): "
                                 f"windows and variable values may differ, data findings are classified unknown")
        versions = tuple(str(view.manifest.get(self.provider.tool_version_key)) for view in (self.before, self.after))
        if versions[0] != versions[1]:
            self.warnings.append(f"The snapshots were taken with different {self.provider.tool_label} versions: {versions[0]} and {versions[1]}")

    def ignored(self, finding: Finding) -> bool:
        """
        Whether the user's ignore paths drop a finding; a definition finding loses only its ignored changes.

        :param finding:
        :return:
        """

        patterns = self.options.ignore_paths
        if not patterns:
            return False
        if any(fnmatch.fnmatchcase(finding.path, pattern) for pattern in patterns):
            return True
        changes = finding.details.get("changes")
        if isinstance(changes, list) and changes:
            kept = [change for change in changes if not any(fnmatch.fnmatchcase(f"{finding.path}/{change['path']}", pattern) for pattern in patterns)]
            if not kept:
                return True
            if len(kept) != len(changes):
                finding.details["changes"] = kept
                finding.details["ignored_changes"] = len(changes) - len(kept)
        return False

    def write(self, findings: list[Finding], suppressed: list[str]) -> Comparison:
        """
        findings.json, summary.json, report.md.

        :param findings:
        :param suppressed:
        :return:
        """

        profile = self.provider.report_profile
        comparison_id = self.storage.comparison_id(self.before.id, self.after.id)
        result = verdict(findings, self.partial)
        counts = count_findings(findings)
        summary = {"comparison_id": comparison_id, "verdict": result, "partial": self.partial, "counts": counts, "headlines": headlines(findings, profile),
                   "top_findings": [finding.to_compact() for finding in findings if finding.classification not in ("pre_existing", "improvement")][:MAX_TOP_FINDINGS],
                   "inputs": {side: self.side_summary(view) for side, view in (("before", self.before), ("after", self.after))} | {"windows": self.windows_summary()},
                   "warnings": self.warnings, "suppressed": suppressed, "parameters": self.options.to_dict()}
        self.storage.write_comparison_file(comparison_id, "findings.json", dumps({"comparison_id": comparison_id, "findings": [finding.to_full() for finding in findings]}))
        self.storage.write_comparison_file(comparison_id, "summary.json", dumps(summary))
        self.storage.write_comparison_file(comparison_id, "report.md", comparison_report(summary, findings, profile))
        path = self.storage.comparison_path(comparison_id)
        return Comparison(comparison_id, result, findings, summary, {name: str(path / name) for name in COMPARISON_FILES}, self.warnings, self.partial)

    def side_summary(self, view: SnapshotView) -> dict[str, Any]:
        """
        A snapshot in the comparison's inputs: the generic keys and the provider's (compare_summary).

        :param view:
        :return:
        """

        manifest = view.manifest
        return {"snapshot_id": view.id, "label": manifest.get("label"), "created": manifest.get("created"), "status": manifest.get("status"),
                self.provider.tool_version_key: manifest.get(self.provider.tool_version_key), "anchor": manifest.get("anchor"),
                "baseline_snapshot_id": manifest.get("baseline_snapshot_id"), "server_key": manifest.get("server_key"), "counts": manifest.get("counts"),
                "context": manifest.get("context") or {}, **self.provider.compare_summary(view)}

    def windows_summary(self) -> dict[str, Any]:
        """
        The anchors and whether the windows were replayed.

        :return:
        """

        return {"before_anchor": self.before.manifest.get("anchor"), "after_anchor": self.after.manifest.get("anchor"),
                "replayed": self.baseline_matches and self.before.manifest.get("anchor_ms") == self.after.manifest.get("anchor_ms")}
