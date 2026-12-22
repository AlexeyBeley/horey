"""
Testing the snapshot_api target configurations (schema, resolution, provider files) and the product registry (lazy
import, failure isolation, contract version check). Offline.
"""

import json
from pathlib import Path

import pytest
import fake_product

from horey.snapshot_api.config import TargetConfiguration, TargetConfigurationError, TargetResolver
from horey.snapshot_api.products import ProductRegistry, ProductUnavailableError, create_tool_name, storage_tool_names

# pylint: disable= missing-function-docstring

PRODUCTS = ("fake", "fake_other")


@pytest.mark.unit
def test_schema_errors_are_listed() -> None:
    with pytest.raises(TargetConfigurationError) as error_info:
        TargetConfiguration.from_dict({"product": "unknown_horey", "name": "a b", "providers": {"rest": {"configuration_name": "../x"}}, "extra": 1,
                                       "profile": [], "suppressions": [1]}, "snapshot_api_configuration_horey.json", PRODUCTS)
    message = str(error_info.value)
    for text in ("unknown key 'extra'", "product must be one of ['fake', 'fake_other']", "name must be a short name",
                 "providers.rest.configuration_name must be a file name", "profile must be an object", "suppressions must be a list"):
        assert text in message, text
    target = TargetConfiguration.from_dict({"product": "fake", "name": "target_horey", "providers": {"items": {"configuration_name": "items_horey.json"}}},
                                           "snapshot_api_configuration_horey.json", PRODUCTS)
    assert target.provider("items")["configuration_name"] == "items_horey.json"
    with pytest.raises(TargetConfigurationError, match="providers.aws needs configuration_name, domain_name"):
        target.provider("aws", ("configuration_name", "domain_name"))


@pytest.mark.unit
def test_resolver_from_directory(tmp_path: Path) -> None:
    for suffix, product in (("", "fake"), ("_two", "fake"), ("_other", "fake_other")):
        (tmp_path / f"snapshot_api_configuration{suffix}.json").write_text(json.dumps(
            {"product": product, "name": f"target{suffix or '_one'}", "providers": {"items": {"configuration_name": f"items{suffix}.json"}}}))
    (tmp_path / "items.json").write_text("{}")
    (tmp_path / "snapshot_api_configurationx.json").write_text("{}")
    resolver = TargetResolver.from_directory(tmp_path, PRODUCTS)
    assert resolver.names() == ["snapshot_api_configuration.json", "snapshot_api_configuration_other.json", "snapshot_api_configuration_two.json"]
    assert resolver.names("fake_other") == ["snapshot_api_configuration_other.json"]
    assert resolver.resolve(None, "fake_other").name == "target_other"
    with pytest.raises(TargetConfigurationError, match="There are 2 fake target configurations"):
        resolver.resolve(None, "fake")
    with pytest.raises(TargetConfigurationError, match="is for fake_other, not fake"):
        resolver.resolve("snapshot_api_configuration_other.json", "fake")
    target = resolver.load("snapshot_api_configuration.json")
    assert resolver.provider_file(target, "items") == str(tmp_path / "items.json")
    with pytest.raises(TargetConfigurationError, match="does not exist in the configurations directory"):
        resolver.provider_file(resolver.load("snapshot_api_configuration_two.json"), "items")
    assert resolver.find("fake", "items", "items_two.json") == "snapshot_api_configuration_two.json" and resolver.find("fake", "items", "none.json") is None
    with pytest.raises(TargetConfigurationError, match="Unknown target configuration"):
        resolver.load("snapshot_api_configuration_missing.json")
    with pytest.raises(ValueError, match="File name expected"):
        resolver.file_path("../etc/passwd")


@pytest.mark.unit
def test_registry_imports_lazily_and_isolates_failures() -> None:
    registry = ProductRegistry(fake_product.CLASSES)
    assert registry.names == ("fake", "fake_other", "broken", "old_contract")
    assert set(registry.available()) == {"fake", "fake_other"}
    with pytest.raises(ProductUnavailableError, match="failed to import"):
        registry.get("broken")
    with pytest.raises(ProductUnavailableError, match="snapshot contract 0.9.0"):
        registry.get("old_contract")
    with pytest.raises(ProductUnavailableError, match="Unknown product"):
        registry.get("unknown_horey")
    assert registry.get("fake").descriptor.name == "fake"
    assert create_tool_name("opensearch") == "snapshot_api_opensearch_create" and dict(storage_tool_names("grafana"))["create"] == "snapshot_api_grafana_create"
    storage = registry.get("fake").storage("/tmp/horey-unused")
    assert storage.settings.tool("list") == "snapshot_api_list" and storage.settings.tool("create") == "snapshot_api_fake_create"
