"""
Testing the value types of horey.snapshot_contract.model. Offline.
"""

import dataclasses

import pytest

from horey.snapshot_contract.model import (CLASSIFICATIONS, PROBLEM_CLASSIFICATIONS, SEVERITIES, Identity, PreflightCheck, PreflightResult,
                                           SnapshotOptionsBase, StorageSettings)
from horey.snapshot_contract.paths import check_relative_path, safe_name
from horey.snapshot_contract.versions import parse_version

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


@pytest.mark.unit
def test_identity_from_address() -> None:
    identity = Identity.from_address("https://user-horey:password-horey@Grafana.Horey.com/sub/", "namespace-horey")
    assert identity.to_dict() == {"server_key": "https://grafana.horey.com:443/sub|namespace-horey", "server_host": "grafana.horey.com",
                                  "server_url": "https://grafana.horey.com/sub"}
    assert Identity.from_address("http://search.horey.com:9200").server_key == "http://search.horey.com:9200"
    assert Identity.from_address("http://search.horey.com:9200").server_url == "http://search.horey.com:9200"


@pytest.mark.unit
def test_preflight_results() -> None:
    assert PreflightResult.passed({"version": "3.9.0"}).outcome == "passed" and PreflightResult.failed("403", 403, "GET _cat/indices").status_code == 403
    assert PreflightResult.not_available("404").outcome == "not_available" and PreflightResult.warning("no datapoints").outcome == "warning"
    check = PreflightCheck("check.horey", "area", "rest", "Check Horey", lambda ctx: PreflightResult.passed())
    assert check.required and check.stage == "lanes" and check.run(None).outcome == "passed"


@pytest.mark.unit
def test_options_base_validation_and_round_trip() -> None:
    options = SnapshotOptionsBase(concurrency=2, context={"tag": "tag-horey"})
    options.validate()
    assert SnapshotOptionsBase.from_dict({**options.to_dict(), "unknown_horey": 1}) == options
    for values, message in (({"concurrency": 0}, "concurrency must be a positive integer"), ({"retry_max_seconds": -1}, "retry_max_seconds must be a positive number"),
                            ({"max_runtime_seconds": 0}, "max_runtime_seconds must be a positive number of seconds or None"),
                            ({"context": []}, "context must be a dict")):
        with pytest.raises(ValueError, match=message):
            SnapshotOptionsBase(**values).validate()


@pytest.mark.unit
def test_versions_and_paths() -> None:
    assert parse_version("v12.2.1+security-01") == (12, 2, 1) and parse_version("3.9") == (3, 9, 0) and parse_version("latest") is None
    assert safe_name("index_horey-2026.12") == "index_horey-2026.12" and "/" not in safe_name("a/../b") and safe_name("x" * 200) != "x" * 200
    assert str(check_relative_path("section/item.json")) == "section/item.json"
    with pytest.raises(ValueError):
        check_relative_path("../item.json")
