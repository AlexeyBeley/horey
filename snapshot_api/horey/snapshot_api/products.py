"""
The product registry of horey.snapshot_api: every product (Grafana, OpenSearch) is imported lazily, the first time it is
used, so a product whose provider package fails to import is reported and leaves the others usable. Registering a
product checks that its provider was written against the same major version of the snapshot contract.

A product binds a provider (horey.snapshot_contract) to snapshot_api: its storage (with snapshot_api's tool names in the
messages), the validation of its targets, a live provider for a target, its own tools.
"""

import dataclasses
import importlib
import threading
from pathlib import Path
from typing import Any

from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter
from horey.infrastructure_api.snapshot_engine.storage import SnapshotStorage
from horey.snapshot_contract import CONTRACT_VERSION, contract_major

# The products: name -> "module:class".
PRODUCT_CLASSES = {"grafana": "horey.snapshot_api.grafana_product:GrafanaProduct", "opensearch": "horey.snapshot_api.opensearch_product:OpenSearchProduct"}
GENERIC_TOOL_NAMES = {"list": "snapshot_api_list", "status": "snapshot_api_status", "compare": "snapshot_api_compare", "delete": "snapshot_api_delete",
                      "get": "snapshot_api_get", "health": "snapshot_api_health", "get_finding": "snapshot_api_get_finding"}


class ProductUnavailableError(RuntimeError):
    """
    A product can not be used: its provider failed to import, or was written against another contract.
    """


def create_tool_name(product: str) -> str:
    """
    The create tool of a product.

    :param product:
    :return:
    """

    return f"snapshot_api_{product}_create"


def storage_tool_names(product: str) -> tuple[tuple[str, str], ...]:
    """
    The tool names the storage messages of a product point to.

    :param product:
    :return:
    """

    return (("list", GENERIC_TOOL_NAMES["list"]), ("create", create_tool_name(product)), ("status", GENERIC_TOOL_NAMES["status"]),
            ("compare", GENERIC_TOOL_NAMES["compare"]), ("delete", GENERIC_TOOL_NAMES["delete"]))


class Product:
    """
    A product of snapshot_api. Subclasses set name and implement load (the lazy import of the provider package),
    validate_target and make_provider.
    """

    name = ""
    # The provider section whose configuration name a manifest records (e.g. "grafana").
    provider_key = ""

    def __init__(self) -> None:
        self._descriptor: Any = None

    def load(self) -> Any:
        """
        Import the provider package; return the offline descriptor.

        :return:
        """

        raise NotImplementedError

    @property
    def descriptor(self) -> Any:
        """
        The offline descriptor (horey.snapshot_contract's SnapshotProviderDescriptor).

        :return:
        """

        if self._descriptor is None:
            self._descriptor = self.load()
        return self._descriptor

    def storage(self, root: str | Path | None = None) -> SnapshotStorage:
        """
        The product's snapshot storage, its messages naming snapshot_api's tools.

        :param root: default: the provider's environment variable, else its default directory
        :return:
        """

        settings = dataclasses.replace(self.descriptor.storage_settings, tool_names=storage_tool_names(self.name))
        return SnapshotStorage(settings, root)

    def validate_target(self, target: Any) -> None:
        """
        Check a target's product keys; raise TargetConfigurationError listing the problems.

        :param target:
        :return:
        """

        raise NotImplementedError

    def make_provider(self, target: Any, resolver: Any) -> tuple[Any, str]:
        """
        A live provider for a target.

        :param target:
        :param resolver: a TargetResolver (provider configuration files)
        :return: (provider, the configuration name the manifest records)
        """

        raise NotImplementedError

    def target_for_manifest(self, manifest: dict[str, Any], resolver: Any) -> str | None:
        """
        The target a snapshot continues with: the one whose provider_key section names the configuration the manifest
        records.

        :param manifest:
        :param resolver:
        :return: a target file name, None - unknown (the product's only target is used)
        """

        name = manifest.get("configuration_name")
        return resolver.find(self.name, self.provider_key, name) if self.provider_key and name else None

    def compare_options(self, target: Any = None) -> Any:
        """
        The compare options, with the target's suppressions.

        :param target: a TargetConfiguration, None - the defaults
        :return:
        """

        return self.descriptor.make_compare_options(**({"suppressions": list(target.suppressions)} if target is not None else {}))

    def create(self, api: Any, label: str, values: dict[str, Any], baseline_snapshot_id: str = "", snapshot_id: str = "",  # pylint: disable= too-many-arguments, too-many-positional-arguments
               configuration_name: str | None = None, **snapshotter_arguments: Any) -> tuple[Any, Any, str]:
        """
        Create or continue a snapshot of a target.

        :param api: the SnapshotApi
        :param label:
        :param values: the options, the provider's make_options (when continuing only max_runtime_seconds counts)
        :param baseline_snapshot_id:
        :param snapshot_id: continue this snapshot
        :param configuration_name: the target, None - the target the snapshot was taken with, or the only one
        :param snapshotter_arguments: progress_callback, clock, preflight_runner
        :return: (snapshot, storage, the target file name)
        """

        storage = api.storage(self)
        if snapshot_id and not configuration_name:
            configuration_name = self.target_for_manifest(storage.load_manifest(snapshot_id), api.resolver)
        target = api.target(configuration_name, self.name)
        provider, recorded_name = api.provider(target)
        snapshotter = Snapshotter(provider, storage, configuration_name=recorded_name, **snapshotter_arguments)
        snapshot = snapshotter.create(label, provider.make_options(**values), baseline_id=baseline_snapshot_id or None, snapshot_id=snapshot_id or None)
        return snapshot, storage, target.file_name

    def register_tools(self, registry: Any, api: Any) -> None:
        """
        The product's own tools (create, preflight). Must not import the provider package at registration.

        :param registry:
        :param api: the SnapshotApi
        :return:
        """


class ProductRegistry:
    """
    The products, imported on first use; a failed import is remembered and reported, the other products stay usable.
    """

    def __init__(self, classes: dict[str, str] | None = None) -> None:
        """
        :param classes: name -> "module:class", default PRODUCT_CLASSES
        """

        self.classes = dict(PRODUCT_CLASSES if classes is None else classes)
        self._products: dict[str, Product] = {}
        self._errors: dict[str, str] = {}
        self._lock = threading.Lock()

    @property
    def names(self) -> tuple[str, ...]:
        """
        Every product name, available or not.

        :return:
        """

        return tuple(self.classes)

    def product(self, name: str) -> Product:
        """
        A product object, its provider not imported yet (its tools can be registered).

        :param name:
        :return:
        """

        with self._lock:
            if name not in self._products:
                if name not in self.classes:
                    raise ProductUnavailableError(f"Unknown product {name!r}, one of {list(self.classes)}")
                if name in self._errors:
                    raise ProductUnavailableError(self._errors[name])
                module_name, class_name = self.classes[name].split(":")
                try:
                    self._products[name] = getattr(importlib.import_module(module_name), class_name)()
                except Exception as error_inst:  # pylint: disable= broad-exception-caught
                    self._errors[name] = f"The {name} product is not available: {module_name} failed to import ({type(error_inst).__name__}: {error_inst})"
                    raise ProductUnavailableError(self._errors[name]) from error_inst
            return self._products[name]

    def get(self, name: str) -> Product:
        """
        A usable product: its provider imported and of the contract's major version.

        :param name:
        :return:
        """

        if name in self._errors:
            raise ProductUnavailableError(self._errors[name])
        product = self.product(name)
        try:
            descriptor = product.descriptor
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            self._errors[name] = f"The {name} product is not available: its provider failed to import ({type(error_inst).__name__}: {error_inst})"
            raise ProductUnavailableError(self._errors[name]) from error_inst
        if contract_major(descriptor.contract_version) != contract_major(CONTRACT_VERSION):
            self._errors[name] = (f"The {name} product is not available: its provider was written against snapshot contract {descriptor.contract_version}, "
                                  f"snapshot_api uses {CONTRACT_VERSION}")
            raise ProductUnavailableError(self._errors[name])
        return product

    def available(self) -> dict[str, Product]:
        """
        Every usable product.

        :return:
        """

        ret = {}
        for name in self.classes:
            try:
                ret[name] = self.get(name)
            except ProductUnavailableError:
                continue
        return ret

    def status(self) -> dict[str, str]:
        """
        "available" or why not, per product.

        :return:
        """

        self.available()
        return {name: self._errors.get(name, "available") for name in self.classes}
