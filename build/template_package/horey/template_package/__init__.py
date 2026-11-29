"""
Sample project
"""

from importlib.metadata import PackageNotFoundError, version as _package_version
from . import *

try:
    __version__ = _package_version("horey.template_package")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"


__all__ = ["project_code"]
