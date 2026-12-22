"""
Testing the value types of horey.snapshot_contract.model. Offline.
"""

import dataclasses

import pytest

from horey.snapshot_contract.model import CLASSIFICATIONS, PROBLEM_CLASSIFICATIONS, SEVERITIES, StorageSettings

# pylint: disable= missing-function-docstring


@pytest.mark.unit
def test_storage_settings() -> None:
    settings = StorageSettings("product_horey", "HOREY_PRODUCT_HOREY_SNAPSHOTS_DIR", "product_horey", tool_names=(("list", "tool_horey_list"),))
    assert settings.tool("list") == "tool_horey_list" and settings.tool("compare") == "snapshot_compare", "defaults for the rest"
    assert settings.version_key == "product_horey_version" and settings.retention_limit == 3 and settings.default_directory is None
    assert settings.product_version({"product_horey": {"version": "3.9.0"}}) == "3.9.0" and settings.product_version({}) is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.product = "other"  # type: ignore[misc]


@pytest.mark.unit
def test_severities_and_classifications() -> None:
    assert SEVERITIES[0] == "critical" and SEVERITIES[-1] == "info"
    assert PROBLEM_CLASSIFICATIONS == {"regression", "unknown"} and PROBLEM_CLASSIFICATIONS <= set(CLASSIFICATIONS)
