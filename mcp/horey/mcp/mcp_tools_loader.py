"""
Discovers the installed horey packages and external plugins and loads the MCP tools they expose.

An external plugin is any installed distribution declaring an entry point in the horey.mcp.plugins group:

    [project.entry-points."horey.mcp.plugins"]
    plugin_horey = "plugin_horey.mcp_tools:register_mcp_tools"

The entry point name is the plugin name: the tool name prefix and the configuration file name prefix.
"""

import importlib
import importlib.util
import pkgutil
import re
from collections.abc import Callable
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import horey
from horey.h_logger import get_logger
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

logger = get_logger()


class MCPToolsLoader:
    """
    Main class.

    """

    MCP_TOOLS_MODULE_NAME: str = "mcp_tools"
    REGISTER_FUNCTION_NAME: str = "register_mcp_tools"
    PLUGINS_ENTRY_POINT_GROUP: str = "horey.mcp.plugins"
    PLUGIN_NAME_PATTERN: re.Pattern[str] = re.compile(r"^[a-z][a-z0-9_]*$")

    def __init__(self, mcp_server: MCPServer, configurations_dir_path: str | Path | None,
                 packages: list[str] | None = None) -> None:
        """

        :param mcp_server:
        :param configurations_dir_path:
        :param packages: horey package names to load. None - all installed. Plugins are always loaded.
        """

        self.mcp_server: MCPServer = mcp_server
        self.configurations_dir_path: str | Path | None = configurations_dir_path
        self.packages: list[str] | None = packages
        self.loaded_packages: dict[str, list[str]] = {}
        self.failed_packages: dict[str, str] = {}

    @staticmethod
    def discover_packages() -> list[str]:
        """
        Names of the installed horey packages, e.g. ["github_api", "jenkins_api"].

        :return:
        """

        return sorted({name for _, name, is_package in pkgutil.iter_modules(horey.__path__) if is_package})

    @classmethod
    def discover_plugins(cls) -> dict[str, list[EntryPoint]]:
        """
        Installed external plugins: {plugin_name: [entry points]}. More than one entry point - a name conflict.

        :return:
        """

        plugins: dict[str, list[EntryPoint]] = {}
        for entry_point in entry_points(group=cls.PLUGINS_ENTRY_POINT_GROUP):
            plugins.setdefault(entry_point.name, []).append(entry_point)
        return plugins

    def load(self) -> dict[str, list[str]]:
        """
        Register the tools of every package having horey.<package_name>.mcp_tools, then of every external plugin.
        A failing package or plugin is logged and skipped, it does not stop the server.

        :return: {package_name: [tool names]}
        """

        package_names = self.packages if self.packages is not None else self.discover_packages()
        for package_name in package_names:
            try:
                self.load_package(package_name)
            except Exception as error_inst:  # pylint: disable=broad-exception-caught
                logger.exception(f"Failed to load MCP tools of horey.{package_name}")
                self.failed_packages[package_name] = repr(error_inst)

        horey_package_names = set(self.discover_packages())
        for plugin_name, plugin_entry_points in sorted(self.discover_plugins().items()):
            try:
                self.load_plugin(plugin_name, plugin_entry_points, horey_package_names)
            except Exception as error_inst:  # pylint: disable=broad-exception-caught
                logger.exception(f"Failed to load MCP plugin {plugin_name}")
                self.failed_packages[plugin_name] = repr(error_inst)

        logger.info(f"Loaded MCP tools: {self.loaded_packages}")
        return self.loaded_packages

    def load_package(self, package_name: str) -> list[str] | None:
        """
        Register the tools of a single package.

        :param package_name:
        :return: list of tool names, None if the package does not expose tools.
        """

        module_name = f"horey.{package_name}.{self.MCP_TOOLS_MODULE_NAME}"
        try:
            spec = importlib.util.find_spec(module_name)
        except ModuleNotFoundError:
            spec = None

        if spec is None:
            if self.packages is not None:
                raise ModuleNotFoundError(f"{module_name} not found")
            return None

        module = importlib.import_module(module_name)
        register_function: Callable[[MCPToolsRegistry], None] | None = getattr(
            module, self.REGISTER_FUNCTION_NAME, None)
        if register_function is None:
            raise AttributeError(f"{module_name} has no {self.REGISTER_FUNCTION_NAME}(registry) function")

        return self.register(package_name, register_function)

    def load_plugin(self, plugin_name: str, plugin_entry_points: list[EntryPoint],
                    horey_package_names: set[str]) -> list[str]:
        """
        Register the tools of an external plugin.

        :param plugin_name: the entry point name.
        :param plugin_entry_points: all the entry points declaring this name.
        :param horey_package_names: installed horey packages, a plugin can not take their names.
        :return: list of tool names.
        """

        if not self.PLUGIN_NAME_PATTERN.match(plugin_name):
            raise ValueError(f"MCP plugin name must be snake_case: {plugin_name!r}")

        if len(plugin_entry_points) > 1:
            declared_by = [entry_point.dist.name if entry_point.dist else entry_point.value
                           for entry_point in plugin_entry_points]
            raise ValueError(f"MCP plugin name {plugin_name!r} is declared by several distributions: {declared_by}")

        if plugin_name in horey_package_names or plugin_name in self.loaded_packages:
            raise ValueError(f"MCP plugin name {plugin_name!r} collides with a horey package name")

        entry_point = plugin_entry_points[0]
        register_function = entry_point.load()
        if not callable(register_function):
            raise TypeError(f"MCP plugin {plugin_name!r} entry point {entry_point.value} is not callable")

        return self.register(plugin_name, register_function)

    def register(self, package_name: str, register_function: Callable[[MCPToolsRegistry], None]) -> list[str]:
        """
        Run the package or plugin register function with its own registry.

        :param package_name: the tools and configuration files prefix.
        :param register_function:
        :return: list of tool names.
        """

        registry = MCPToolsRegistry(self.mcp_server, package_name, self.configurations_dir_path,
                                    loaded_packages=self.loaded_packages)
        register_function(registry)
        self.loaded_packages[package_name] = registry.tool_names
        return registry.tool_names
