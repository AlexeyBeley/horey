"""
Installs external MCP plugins (packages with pyproject.toml) into the server interpreter with uv.
"""

import importlib
import shutil
import site
import subprocess
import sys

from horey.h_logger import get_logger

logger = get_logger()


class MCPPluginsInstaller:
    """
    Main class.

    """

    def __init__(self, sources: list[str] | None) -> None:
        """

        :param sources: anything "uv pip install" accepts: a directory with pyproject.toml, a git URL, a requirement.
        """

        self.sources: list[str] = sources or []
        self.installed_sources: list[str] = []
        self.failed_sources: dict[str, str] = {}

    def install(self) -> list[str]:
        """
        uv pip install each source into the server interpreter.
        A failing source is logged and skipped, it does not stop the server.

        :return: installed sources.
        """

        if not self.sources:
            return []

        uv_path = shutil.which("uv")
        if uv_path is None:
            raise FileNotFoundError("uv executable was not found in PATH, it is required to install MCP plugins")

        for source in self.sources:
            command = [uv_path, "pip", "install", "--python", sys.executable, source]
            logger.info(f"Installing MCP plugin: {source}")
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                logger.error(f"Failed to install MCP plugin {source}: {result.stderr}")
                self.failed_sources[source] = result.stderr.strip()
                continue
            self.installed_sources.append(source)

        self.refresh_import_paths()
        return self.installed_sources

    @staticmethod
    def refresh_import_paths() -> None:
        """
        Make the distributions installed by this process importable: new modules and
        the .pth files of editable installs, which Python reads only on start.

        :return:
        """

        importlib.invalidate_caches()
        for site_dir_path in site.getsitepackages():
            site.addsitedir(site_dir_path)
