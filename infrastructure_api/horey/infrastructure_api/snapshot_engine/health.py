"""
The single-snapshot health check: the problems one snapshot shows by itself and the upgrade risks, produced by the
provider's health_checks hook through a HealthContext, then grouped and ordered. SnapshotView is the read access to one
stored snapshot the health check and the comparison share.
"""

import functools
from typing import Any

from horey.snapshot_contract.findings import Finding, FindingCatalog

from horey.infrastructure_api.snapshot_engine.findings import finalize_findings
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage


class SnapshotView:
    """
    Read access to one snapshot's files (horey.snapshot_contract's SnapshotView).
    """

    def __init__(self, storage: SnapshotStorage, snapshot_id: str, manifest: dict[str, Any] | None = None) -> None:
        self.storage = storage
        self.id = snapshot_id
        self.manifest = manifest if manifest is not None else storage.load_manifest(snapshot_id)

    def read(self, relative_path: str, default: Any = None) -> Any:
        """
        A file of the snapshot, default when missing or unreadable.

        :param relative_path:
        :param default:
        :return:
        """

        try:
            value = self.storage.read_json(self.id, relative_path, default)
        except ValueError:
            return default
        return default if value is None else value

    def files(self, relative_dir: str) -> list[str]:
        """
        The file names of a directory.

        :param relative_dir:
        :return:
        """

        return self.storage.list_files(self.id, relative_dir)


@functools.lru_cache(maxsize=16)
def _catalog(provider: Any) -> FindingCatalog:
    """
    A provider's finding catalog.

    :param provider:
    :return:
    """

    return FindingCatalog(provider.categories, provider.finding_settings)


def catalog_of(provider: Any) -> FindingCatalog:
    """
    A provider's finding catalog (cached per provider object when it is hashable).

    :param provider: a SnapshotProviderDescriptor
    :return:
    """

    try:
        return _catalog(provider)
    except TypeError:
        return FindingCatalog(provider.categories, provider.finding_settings)


class HealthRun:
    """
    One health check (horey.snapshot_contract's HealthContext).
    """

    def __init__(self, view: SnapshotView, target_version: str | None, catalog: FindingCatalog) -> None:
        self.view = view
        self.target_version = target_version
        self.catalog = catalog
        self.findings: list[Finding] = []

    def new_finding(self, category: str, location: dict[str, Any], conditions: Any = (), **fields: Any) -> Finding:
        """
        A finding of the provider's catalog.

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


def health_check(storage: SnapshotStorage, provider: Any, snapshot_id: str, manifest: dict[str, Any] | None = None,
                 target_version: str | None = None) -> list[Finding]:
    """
    The problems a snapshot shows by itself, and the upgrade risks; target_version adds the provider's checks against
    it. Identical problems are grouped.

    :param storage:
    :param provider: a SnapshotProviderDescriptor
    :param snapshot_id:
    :param manifest: already in memory (while the snapshot is finalized), None - read
    :param target_version: e.g. "13.4.0"
    :return: findings, most severe first
    """

    run = HealthRun(SnapshotView(storage, snapshot_id, manifest), target_version, catalog_of(provider))
    provider.health_checks(run)
    return finalize_findings(run.findings)
