"""
The provider conformance tests: every provider's tests subclass ProviderConformanceTests and get the checks of the
contract, without the engine (the contexts are the testing fakes):

    class TestProductHoreyConformance(ProviderConformanceTests):
        pytestmark = pytest.mark.unit
        step_fields = {...}            # the fields its next step templates use

        def make_provider(self):
            return ProductHoreyProvider(...)

The class name has no Test prefix, so pytest collects only the subclasses. The contract does not import pytest: the
subclass sets the markers.
"""

from typing import Any, Mapping

from horey.snapshot_contract import CONTRACT_VERSION, contract_major
from horey.snapshot_contract.findings import FindingCatalog
from horey.snapshot_contract.model import (CLASSIFICATIONS, SEVERITIES, FindingCategory, FindingSettings, Identity, Phase, PreflightCheck, ReportProfile,
                                           SnapshotOptionsBase, StorageSettings)
from horey.snapshot_contract.testing import FakeCaptureContext, FakeClock, FakeCompareContext, FakeHealthContext, FakeSnapshotView

DESCRIPTOR_MEMBERS = ("name", "contract_version", "format_version", "tool_label", "tool_version_key", "storage_settings", "finding_settings", "categories",
                      "report_profile", "local_preflight", "make_compare_options", "compare_areas", "compare_summary", "health_checks", "version_of")
PROVIDER_MEMBERS = ("make_options", "error_classifier", "identity", "configure_client", "preflight_checks", "preflight_record", "manifest_fields",
                    "capture_phases", "capture_progress", "finish_capture")
PREFLIGHT_STAGES = ("gate", "lanes")


class ProviderConformanceTests:
    """
    The contract's checks of a provider. Subclasses implement make_provider (and make_descriptor when the offline
    descriptor is another object) and set step_fields.
    """

    step_fields: dict[str, Any] = {}
    snapshot_view_files: dict[str, Any] = {}

    def make_provider(self) -> Any:
        """
        A live provider (its client never called by these tests).

        :return:
        """

        raise NotImplementedError

    def make_descriptor(self) -> Any:
        """
        The offline descriptor; default: the provider.

        :return:
        """

        return self.make_provider()

    def capture_context(self, provider: Any) -> FakeCaptureContext:
        """
        An empty capture of the provider.

        :param provider:
        :return:
        """

        options = provider.make_options()
        manifest = {"snapshot_id": "20261220T030700Z-conformance-000001", "anchor_ms": 1797732300000, "progress": {}, "plan": {},
                    **provider.manifest_fields(options, None, {})}
        manifest.pop("warnings", None)
        return FakeCaptureContext(options, manifest, provider.configure_client(30, None, FakeClock()), provider)

    # The descriptor.

    def test_descriptor_members(self) -> None:
        """
        Every member of the descriptor and the provider, with the contract's types.

        :return:
        """

        descriptor, provider = self.make_descriptor(), self.make_provider()
        for name in DESCRIPTOR_MEMBERS:
            assert hasattr(descriptor, name), f"the descriptor lacks {name}"
        for name in PROVIDER_MEMBERS:
            assert callable(getattr(provider, name, None)), f"the provider lacks {name}"
        assert isinstance(descriptor.name, str) and descriptor.name
        assert contract_major(descriptor.contract_version) == contract_major(CONTRACT_VERSION)
        assert isinstance(descriptor.format_version, str) and isinstance(descriptor.tool_label, str) and isinstance(descriptor.tool_version_key, str)
        assert isinstance(descriptor.storage_settings, StorageSettings) and isinstance(descriptor.finding_settings, FindingSettings)
        assert isinstance(descriptor.report_profile, ReportProfile) and isinstance(descriptor.local_preflight, bool)
        assert isinstance(descriptor.categories, Mapping) and descriptor.categories
        assert isinstance(provider.identity(), Identity) and provider.identity().server_key

    def test_categories(self) -> None:
        """
        Every category has a known severity and classification, its conditions too; the upgrade risks exist.

        :return:
        """

        descriptor = self.make_descriptor()
        for name, category in descriptor.categories.items():
            assert isinstance(category, FindingCategory), name
            assert category.severity in SEVERITIES and category.classification in CLASSIFICATIONS, name
            for condition, severity, classification in category.conditions:
                assert isinstance(condition, str) and (severity is None or severity in SEVERITIES), (name, condition)
                assert classification is None or classification in CLASSIFICATIONS, (name, condition)
        for name in descriptor.report_profile.upgrade_risk_categories + descriptor.report_profile.always_headline_categories:
            assert name in descriptor.categories, name

    def test_titles_and_next_steps_format(self) -> None:
        """
        Every title formats with a full location; every next step formats with the location and step_fields.

        :return:
        """

        descriptor = self.make_descriptor()
        catalog = FindingCatalog(descriptor.categories, descriptor.finding_settings)
        location = {key: f"{key}-horey" for key in descriptor.finding_settings.location_keys}
        for name, category in descriptor.categories.items():
            finding = catalog.new_finding(name, dict(location), message="message horey", before="before horey", after="after horey",
                                          step_fields=dict(self.step_fields))
            assert "{" not in finding.title and finding.title, name
            assert len(finding.next_steps) == len(category.next_steps), f"{name}: a next step needs a field step_fields lacks"
            assert finding.compute_id().startswith("f-")

    def test_compare_options(self) -> None:
        """
        The default compare options validate against the categories and serialize.

        :return:
        """

        descriptor = self.make_descriptor()
        options = descriptor.make_compare_options()
        options.validate(tuple(descriptor.categories))
        assert isinstance(options.to_dict(), dict)
        assert descriptor.make_compare_options(unknown_horey=1).to_dict() == options.to_dict(), "unknown keys are ignored"

    # The provider.

    def test_options_validate_and_round_trip(self) -> None:
        """
        The default options validate and round-trip through to_dict / make_options.

        :return:
        """

        provider = self.make_provider()
        options = provider.make_options()
        assert isinstance(options, SnapshotOptionsBase)
        options.validate()
        assert provider.make_options(**options.to_dict()) == options
        assert provider.make_options(**{**options.to_dict(), "unknown_horey": 1}) == options, "unknown keys are ignored"

    def test_preflight_checks(self) -> None:
        """
        The checks have unique ids, a stage and a lane, and run nothing when listed.

        :return:
        """

        provider = self.make_provider()
        checks = list(provider.preflight_checks(provider.make_options()))
        assert checks and all(isinstance(check, PreflightCheck) for check in checks)
        assert len({check.id for check in checks}) == len(checks)
        assert all(check.stage in PREFLIGHT_STAGES and check.lane and check.title for check in checks)

    def test_phases_have_unique_names(self) -> None:
        """
        capture_phases returns phases with unique names (they are not run).

        :return:
        """

        provider = self.make_provider()
        phases = list(provider.capture_phases(self.capture_context(provider)))
        assert phases and all(isinstance(phase, Phase) for phase in phases)
        assert len({phase.name for phase in phases}) == len(phases)

    def test_progress_and_finish_on_an_empty_capture(self) -> None:
        """
        capture_progress and finish_capture run on a capture that captured nothing.

        :return:
        """

        provider = self.make_provider()
        ctx = self.capture_context(provider)
        provider.capture_progress(ctx)
        provider.finish_capture(ctx)
        assert isinstance(ctx.manifest.get("progress"), dict)

    def test_compare_areas_on_empty_views_add_no_finding(self) -> None:
        """
        Two snapshots without files: the areas run and find nothing.

        :return:
        """

        descriptor = self.make_descriptor()
        before = FakeSnapshotView("20261220T030700Z-before-000001", {"snapshot_id": "20261220T030700Z-before-000001", "status": "complete"},
                                  self.snapshot_view_files)
        after = FakeSnapshotView("20261220T050700Z-after-000002", {"snapshot_id": "20261220T050700Z-after-000002", "status": "complete",
                                                                   "baseline_snapshot_id": "20261220T030700Z-before-000001"}, self.snapshot_view_files)
        ctx = FakeCompareContext(descriptor, before, after)
        assert not ctx.run_areas(), [finding.category for finding in ctx.findings]
        assert isinstance(descriptor.compare_summary(after), dict)

    def test_health_checks_on_an_empty_view(self) -> None:
        """
        A snapshot without files: the health checks run; their findings are of the provider's categories.

        :return:
        """

        descriptor = self.make_descriptor()
        ctx = FakeHealthContext(descriptor, FakeSnapshotView(files=self.snapshot_view_files), "99.0.0")
        descriptor.health_checks(ctx)
        assert all(finding.category in descriptor.categories for finding in ctx.findings)
        assert descriptor.version_of({}) is None or isinstance(descriptor.version_of({}), tuple)
