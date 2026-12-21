"""
The contract between the snapshot engine (horey.infrastructure_api.snapshot_engine) and the product providers: protocols,
value types, pure helpers and test fakes. Standard library only, no stateful logic. See README.md, section "Contract".
"""

from importlib.metadata import PackageNotFoundError, version as _package_version

# The contract evolves additively; a provider written against another major version is refused when registered.
CONTRACT_VERSION = "1.0.0"

try:
    __version__ = _package_version("horey.snapshot_contract")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"


def contract_major(version: str) -> str:
    """
    The major part of a contract version.

    :param version: e.g. "1.2.0"
    :return: e.g. "1"
    """

    return str(version).split(".", maxsplit=1)[0]
