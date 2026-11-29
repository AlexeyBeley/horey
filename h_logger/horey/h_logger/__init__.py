"""
Logging package. Log formatting and routing.
"""

from importlib.metadata import PackageNotFoundError, version as _package_version
from .h_logger import get_logger, get_raw_logger
from .formatter import MultilineFormatter

try:
    __version__ = _package_version("horey.h_logger")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"

__all__ = ["get_logger", "MultilineFormatter", "get_raw_logger"]
