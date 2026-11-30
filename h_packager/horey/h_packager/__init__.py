"""
Horey packages manager: bootstrap environments, install horey packages from source, copy dependencies.
"""

from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    __version__ = _package_version("horey.h_packager")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"
