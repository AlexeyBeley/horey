"""
The core of horey.snapshot_api, shared by the MCP tools and the CLI: the products, their storages, the targets, and the
lookup of a snapshot (or a comparison) by id across the products - the product of a snapshot is read from its storage
and manifest, so the generic tools need no product argument unless two products hold the same id.
"""

from pathlib import Path
from typing import Any

from horey.infrastructure_api.snapshot_engine.storage import COMPARISON_ID_REGEX, SnapshotNotFoundError, SnapshotStorage

from horey.snapshot_api.config import TargetConfiguration, TargetResolver
from horey.snapshot_api.products import Product, ProductRegistry, ProductUnavailableError


class SnapshotApi:
    """
    The products, storages and targets of one snapshot_api (an MCP server or a CLI run).
    """

    def __init__(self, products: ProductRegistry, resolver: TargetResolver, root: str | Path | None = None) -> None:
        """
        :param products:
        :param resolver: the target and provider configuration files
        :param root: one storage root for every product (the CLI's --root), None - each product's default
        """

        self.products = products
        self.resolver = resolver
        self.root = root
        self._storages: dict[str, SnapshotStorage] = {}

    def storage(self, product: Product) -> SnapshotStorage:
        """
        A product's storage.

        :param product:
        :return:
        """

        if product.name not in self._storages:
            self._storages[product.name] = product.storage(self.root)
        return self._storages[product.name]

    @staticmethod
    def owns(product: Product, manifest: dict[str, Any]) -> bool:
        """
        Whether a manifest is of a product: its "product" key, else the product's version block (Grafana manifests have
        no product key).

        :param product:
        :param manifest:
        :return:
        """

        descriptor = product.descriptor
        if manifest.get("product"):
            return manifest["product"] == descriptor.name
        return descriptor.storage_settings.version_block in manifest

    def products_of(self, product: str = "") -> list[Product]:
        """
        The usable products, or the given one (an error when it is not usable).

        :param product: a product name, "" - every usable product
        :return:
        """

        if product:
            return [self.products.get(product)]
        return list(self.products.available().values())

    def locate(self, snapshot_id: str, product: str = "") -> tuple[Product, SnapshotStorage]:
        """
        The product and storage of a snapshot or comparison id.

        :param snapshot_id: a snapshot id, or a comparison id (<before id>__<after id>)
        :param product: required only when two products hold the id
        :return:
        """

        match = COMPARISON_ID_REGEX.fullmatch(snapshot_id) if isinstance(snapshot_id, str) else None
        lookup_id = match.group("before") if match else snapshot_id
        candidates = self.products_of(product)
        if not candidates:
            raise ProductUnavailableError(f"No product is available: {self.products.status()}")
        found = []
        for candidate in candidates:
            storage = self.storage(candidate)
            storage.check_snapshot_id(lookup_id)
            if storage.exists(lookup_id) and self.owns(candidate, storage.load_manifest(lookup_id)):
                found.append((candidate, storage))
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise ValueError(f"Snapshot {lookup_id} exists for {[item[0].name for item in found]}: pass product, one of them")
        raise self.storage(candidates[0]).not_found_error(lookup_id)

    def target(self, configuration_name: str | None, product: str) -> TargetConfiguration:
        """
        A target of a product, checked by the product.

        :param configuration_name: a target file name, None - the product's only target
        :param product:
        :return:
        """

        target = self.resolver.resolve(configuration_name, product)
        self.products.get(product).validate_target(target)
        return target

    def provider(self, target: TargetConfiguration) -> tuple[Any, str]:
        """
        A live provider for a target.

        :param target:
        :return: (provider, the configuration name its manifests record)
        """

        return self.products.get(target.product).make_provider(target, self.resolver)

    def manifests(self, product: str = "") -> list[tuple[Product, dict[str, Any]]]:
        """
        Every snapshot manifest of the products (or of one), with its product.

        :param product:
        :return:
        """

        ret = []
        for candidate in self.products_of(product):
            storage = self.storage(candidate)
            ret += [(candidate, manifest) for manifest in storage.list_manifests() if self.owns(candidate, manifest)]
        return ret

    def delete(self, snapshot_id: str, product: str = "") -> dict[str, Any]:
        """
        Delete a snapshot and its comparisons; an unknown id deletes nothing.

        :param snapshot_id:
        :param product:
        :return:
        """

        try:
            _, storage = self.locate(snapshot_id, product)
        except SnapshotNotFoundError:
            return {"snapshot_id": snapshot_id, "deleted": False, "note": "No such snapshot: nothing to delete"}
        return {"snapshot_id": snapshot_id, "deleted": True, "comparisons_deleted": storage.delete(snapshot_id)}
