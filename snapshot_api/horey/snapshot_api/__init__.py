"""
Snapshots of a product (Grafana, OpenSearch) before and after an upgrade, compared to find regressions: the product
registry, the OpenSearch composite, the target configuration, the MCP tools and the command line. The generic logic is
horey.infrastructure_api.snapshot_engine, the product logic the providers behind horey.snapshot_contract.
"""

from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    __version__ = _package_version("horey.snapshot_api")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"
