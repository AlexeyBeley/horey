"""
The contract's conformance checks of the OpenSearch REST snapshot provider. Offline.
"""

from typing import Any

import pytest
from snapshot_support import make_provider

from horey.opensearch_api.snapshot_provider import OPENSEARCH_DESCRIPTOR
from horey.snapshot_contract.testing.conformance import ProviderConformanceTests

# pylint: disable= missing-function-docstring


class TestOpenSearchRESTConformance(ProviderConformanceTests):
    """
    The contract's checks.
    """

    pytestmark = pytest.mark.unit
    step_fields = {"period_end": 1797732300000, "time_from": "1797638400000", "time_to": "1797724800000", "time_field": "timestamp_horey",
                   "object_type": "dashboard", "tenant": "global_tenant", "repository": "cs-automated-horey",
                   "snapshot_id": "20261220T030700Z-horey-000001", "path": "cluster/health.json"}

    def make_provider(self) -> Any:
        return make_provider()

    def make_descriptor(self) -> Any:
        return OPENSEARCH_DESCRIPTOR
