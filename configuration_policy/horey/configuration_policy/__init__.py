"""
Configuration policy
"""


from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    __version__ = _package_version("horey.configuration_policy")
except PackageNotFoundError:  # running from source tree without installation
    __version__ = "0.0.0"
