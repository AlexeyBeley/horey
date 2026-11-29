"""
Async execution orchestrator.
"""

from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    __version__ = _package_version("horey.async_orchestrator")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"
