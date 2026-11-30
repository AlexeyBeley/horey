"""
Horey packages manager entry point. Uses standard library only - runs before anything is installed.

python h_packager.py bootstrap --pip_api_configuration pip_api_configuration.py
python h_packager.py install horey.package_horey [--force_reinstall] --pip_api_configuration pip_api_configuration.py
python h_packager.py copy_horey_dependencies --package_name package_horey --dst_dir_path /tmp/build_horey \
    --pip_api_configuration pip_api_configuration.py

"""

import argparse
import importlib
import json
import os
import shutil
import sys
import logging
import urllib.request
import zipfile
from pathlib import Path
from time import perf_counter

handler = logging.StreamHandler()
formatter = logging.Formatter(
    "[%(asctime)s] %(levelname)s:%(filename)s:%(lineno)s: %(message)s"
)
handler.setFormatter(formatter)
logger = logging.getLogger("h_packager")
logger.setLevel("INFO")
if not logger.handlers:
    logger.addHandler(handler)

PIP_MINIMUM_VERSION = "25.1.1"
GITHUB_RAW_URL = "https://raw.githubusercontent.com/AlexeyBeley/horey"
GITHUB_BRANCH_NAME = "main"
STANDALONE_FILE_NAMES = ["requirement.py", "package.py", "standalone_methods.py"]
STANDALONE_REPO_SUB_PATH = ("h_packager", "horey", "h_packager")
BOOTSTRAP_HOREY_PACKAGES = ["horey.h_packager", "horey.pip_api"]

COMMAND_BOOTSTRAP = "bootstrap"
COMMAND_INSTALL = "install"
COMMAND_COPY_HOREY_DEPENDENCIES = "copy_horey_dependencies"


class Standalone:
    """
    Standalone data. A.K.A. global
    """
    methods = None


def load_module(module_full_path):
    """
    Dynamically load python module.

    @param module_full_path:
    @return:
    """

    module_path = os.path.dirname(module_full_path)
    sys.path.insert(0, module_path)
    module_name = os.path.splitext(os.path.basename(module_full_path))[0]
    module = importlib.import_module(module_name)
    module = importlib.reload(module)

    popped_path = sys.path.pop(0)
    if popped_path != module_path:
        raise RuntimeError(
            f"System Path must not be changed while importing configuration_policy: {module_full_path}. "
            f"Changed from {module_path} to {popped_path}"
        )

    return module


def get_default_dir():
    """
    Generate default build directory for downloads.

    :return:
    """

    default_dir_path = os.path.join(os.path.abspath(os.path.dirname(__file__)), "h_packager_default_dir")
    if not os.path.exists(default_dir_path):
        os.makedirs(default_dir_path, exist_ok=True)
    return default_dir_path


def build_parser():
    """
    Command line parser.

    :return:
    """

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pip_api_configuration", type=str, help="Python configuration file path")

    parser = argparse.ArgumentParser(prog="h_packager", description="Horey packages manager")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(COMMAND_BOOTSTRAP, parents=[common],
                          help="Prepare global python or venv: pip, venv, horey.h_packager, horey.pip_api")

    install_parser = subparsers.add_parser(COMMAND_INSTALL, parents=[common],
                                           help="Install requirement, horey packages from source code")
    install_parser.add_argument("requirement", type=str, help="Requirement string, e.g. horey.package_horey")
    install_parser.add_argument("--force_reinstall", action=argparse.BooleanOptionalAction, default=False)

    copy_parser = subparsers.add_parser(COMMAND_COPY_HOREY_DEPENDENCIES, parents=[common],
                                        help="Copy the package and its recursive horey dependencies")
    copy_parser.add_argument("--package_name", type=str, required=True, help="Package name, e.g. package_horey")
    copy_parser.add_argument("--dst_dir_path", type=str, required=True)
    copy_parser.add_argument("--force", action=argparse.BooleanOptionalAction, default=False)

    return parser


# pylint: disable= too-many-branches, too-many-locals
def translate_legacy_arguments(argv):
    """
    Translate pip_api_make.py flags to h_packager command line.
    --install X -> install X, --bootstrap -> bootstrap, --copy_horey_dependencies -> copy_horey_dependencies.
    Same precedence as pip_api_make: copy_horey_dependencies, bootstrap, install.

    :param argv:
    :return:
    """

    value_options = {"--pip_api_configuration", "--dst_dir_path", "--package_name", "--install"}
    command_options = {COMMAND_BOOTSTRAP: {"--pip_api_configuration"},
                       COMMAND_INSTALL: {"--pip_api_configuration", "--force_reinstall", "--no-force_reinstall"},
                       COMMAND_COPY_HOREY_DEPENDENCIES: {"--pip_api_configuration", "--dst_dir_path", "--package_name",
                                                         "--force", "--no-force"}}

    options = []
    flags = set()
    requirement = None
    index = 0
    while index < len(argv):
        argument = argv[index]
        name, has_inline_value, inline_value = argument.partition("=")
        if name in value_options:
            if has_inline_value:
                value = inline_value
            else:
                index += 1
                if index >= len(argv):
                    raise ValueError(f"Missing value for {name}")
                value = argv[index]
            if name == "--install":
                requirement = value
            else:
                options.append((name, value))
        else:
            flags.add(argument)
        index += 1

    if "--copy_horey_dependencies" in flags:
        command = [COMMAND_COPY_HOREY_DEPENDENCIES]
    elif "--bootstrap" in flags:
        command = [COMMAND_BOOTSTRAP]
    elif requirement:
        command = [COMMAND_INSTALL, requirement]
    else:
        raise ValueError(f"Expecting for 'bootstrap', 'install' or 'copy_horey_dependencies' command: {argv}")

    allowed = command_options[command[0]]
    ret = list(command)
    for name, value in options:
        if name in allowed:
            ret += [name, value]
    for flag in sorted(flags & allowed):
        ret.append(flag)
    return ret


def init_configuration(arguments):
    """
    Init configuration dict from parsed command line arguments.

    :param arguments: argparse.Namespace
    :return:
    """

    if arguments.pip_api_configuration is not None:
        logger.info(f"Loading configuration from: {os.path.abspath(arguments.pip_api_configuration)}")
        if arguments.pip_api_configuration.endswith(".py"):
            ret = init_configuration_from_py(arguments.pip_api_configuration)
        else:
            raise RuntimeError("Not supported pip_api_configuration file extension")
    else:
        logger.info("Loading default configuration")
        default_dir_path = get_default_dir()

        ret = {"venv_dir_path": default_dir_path,
               "multi_package_repositories": {"horey.": os.path.join(default_dir_path, "horey")},
               "horey_parent_dir_path": default_dir_path,
               }

    ret.update(vars(arguments))
    if arguments.command == COMMAND_INSTALL:
        ret["install"] = arguments.requirement
    return ret


def init_configuration_from_py(file_path):
    """
    Init basic config from python file.

    :param file_path:
    :return:
    """

    data = load_module(file_path)
    data = getattr(data, "main")() if hasattr(data, "main") else data

    ret = {}
    for arg_name in ["venv_dir_path", "multi_package_repositories", "horey_parent_dir_path"]:
        ret[arg_name] = getattr(data, arg_name) if hasattr(data, arg_name) else None

    if not ret.get("horey_parent_dir_path"):
        if ret.get("multi_package_repositories"):
            for repo_path in ret.get("multi_package_repositories").values():
                if not repo_path.strip("/").endswith("horey"):
                    continue
                ret["horey_parent_dir_path"] = os.path.dirname(repo_path)
                break

    return ret


def download_https_file_requests(configs, local_file_path, url):
    """
    Download file from url.
    Why should I use two methods and import requests in the middle of the script?
    Because Microsoft is SHIT, that is why. It fails on SSL validation.

    :param configs:
    :param local_file_path:
    :param url:
    :return:
    """

    standalone_methods = get_standalone_methods(configs)
    return standalone_methods.download_https_file_requests(local_file_path, url)


def download_https_file_urllib(local_file_path, url):
    """
    Download file from url.

    :param local_file_path:
    :param url:
    :return:
    """

    urllib.request.urlretrieve(url, local_file_path)


def find_standalone_methods_file(horey_repo, dst_dir_path):
    """
    Find standalone_methods.py: horey repo source code, this file's directory, or download from github.

    :param horey_repo:
    :param dst_dir_path: Download dir
    :return:
    """

    repo_file_path = os.path.join(horey_repo, *STANDALONE_REPO_SUB_PATH, "standalone_methods.py")
    if os.path.isfile(repo_file_path):
        return repo_file_path

    this_dir_path = os.path.abspath(os.path.dirname(__file__))
    if all(os.path.isfile(os.path.join(this_dir_path, file_name)) for file_name in STANDALONE_FILE_NAMES):
        return os.path.join(this_dir_path, "standalone_methods.py")

    logger.info(f"Horey repo is missing in '{horey_repo}', downloading h_packager standalone files from github.")
    os.makedirs(dst_dir_path, exist_ok=True)
    for file_name in STANDALONE_FILE_NAMES:
        download_https_file_urllib(os.path.join(dst_dir_path, file_name),
                                   f"{GITHUB_RAW_URL}/{GITHUB_BRANCH_NAME}/{'/'.join(STANDALONE_REPO_SUB_PATH)}/{file_name}")
    return os.path.join(dst_dir_path, "standalone_methods.py")


def get_standalone_methods(configs):
    """
    Get StandaloneMethods object either from local source code or from horey github

    :return:
    """

    horey_parent_dir_path = configs.get("horey_parent_dir_path")
    logger.info(f"{horey_parent_dir_path=}")
    dst_dir_path = horey_parent_dir_path or get_default_dir()

    horey_repo = os.path.join(dst_dir_path, "horey")
    venv_dir_path = configs.get("venv_dir_path")
    multi_package_map = configs.get("multi_package_repositories") or {"horey.": horey_repo}

    if Standalone.methods is not None and \
            Standalone.methods.venv_dir_path == venv_dir_path and \
            Standalone.methods.multi_package_repo_to_prefix_map == multi_package_map:
        return Standalone.methods

    module = load_module(find_standalone_methods_file(horey_repo, dst_dir_path))

    Standalone.methods = module.StandaloneMethods(venv_dir_path, multi_package_map)
    module.StandaloneMethods.logger = logger

    logger.info(f"StandaloneMethods initialized with python command: {Standalone.methods.python_interpreter_command=}")
    try:
        response = Standalone.methods.execute(
            f'{Standalone.methods.python_interpreter_command} -c "import sys; print(sys.executable)"')
        logger.info(f"Going to use this python: {response}")
    except RuntimeError:
        # This error can happen when venv is not yet initialized
        pass

    return Standalone.methods


def install_pip(configs):
    """
    Install pip in global python.

    :param configs:
    :return:
    """

    logger.info("Installing pip")
    horey_parent_dir_path = configs.get("horey_parent_dir_path") or get_default_dir()
    standalone_methods = get_standalone_methods(configs)

    command = f"{sys.executable} -m pip -V"
    ret = standalone_methods.execute(command, ignore_on_error_callback=lambda error: "No module named pip" in repr(error))
    stderr = ret.get("stderr")
    if "No module named pip" in stderr:
        pip_installer = os.path.join(horey_parent_dir_path, "get-pip.py")
        download_https_file_urllib(pip_installer, "https://bootstrap.pypa.io/get-pip.py")
        command = f"{sys.executable} {pip_installer}"
        ret = standalone_methods.execute(command)
        if "Successfully installed pip" not in ret.get("stdout").strip("\r\n").split("\n")[-1]:
            raise ValueError(ret)
        command = f"{sys.executable} -m pip -V"
        ret = standalone_methods.execute(command)
    elif stderr:
        raise RuntimeError(ret)

    if "pip" not in ret.get("stdout") or "from" not in ret.get("stdout"):
        raise RuntimeError(f"Malformed output, 'pip' missing in {ret}")

    pip_current = ret.get("stdout").split(" ")[1]
    pip_major = int(pip_current.split(".")[0])
    if pip_major < int(PIP_MINIMUM_VERSION.split('.', maxsplit=1)[0]):
        logger.info(f"Upgrading pip from {pip_current} to =>{PIP_MINIMUM_VERSION}")
        command = f"{sys.executable} -m pip install --break-system-packages --upgrade pip>={PIP_MINIMUM_VERSION}"
        ret = standalone_methods.execute(command)
        stderr = ret.get("stderr")
        if stderr:
            if "Running pip as the 'root'" in stderr and not configs.get("venv_dir_path"):
                return True
            logger.info(f"venv env path : {configs.get('venv_dir_path')}")
            raise RuntimeError(ret)

    return True


def check_package_installed(command_output, package_name):
    """
    Check package in `pip list --format json` output.

    :param command_output:
    :param package_name:
    :return:
    """

    installed_packages = json.loads(command_output["stdout"])
    for dict_package in installed_packages:
        if dict_package.get("name") == package_name:
            return True
    return False


def install_requests(configs):
    """
    Install requests in global python or venv

    :param configs:
    :return:
    """

    logger.info("Installing requests")

    standalone_methods = get_standalone_methods(configs)
    return standalone_methods.install_requirement_from_string(os.path.abspath(__file__), "requests==2.31.0")


def install_wheel(configs):
    """
    Install wheel in global python or venv

    :param configs:
    :return:
    """

    logger.info("Installing wheel")

    standalone_methods = get_standalone_methods(configs)
    return standalone_methods.install_requirement_from_string(os.path.abspath(__file__), "wheel")


def install_setuptools(configs):
    """
    Install setuptools in global python or venv

    :param configs:
    :return:
    """

    logger.info("Installing setuptools")
    standalone_methods = get_standalone_methods(configs)

    return standalone_methods.install_requirement_from_string(os.path.abspath(__file__), "setuptools")


def install_venv(configs):
    """
    Install venv module

    :return:
    """

    logger.info("Installing venv")

    standalone_methods = get_standalone_methods(configs)

    command = f"{sys.executable} -m virtualenv --version"
    ret = standalone_methods.execute(command, ignore_on_error_callback=lambda error: "No module named virtualenv" in repr(error))
    stderr = ret.get("stderr")
    if "No module named virtualenv" in stderr:
        command = f"{sys.executable} -m pip install --break-system-packages virtualenv"
        ret = standalone_methods.execute(command)
        if "Successfully installed" not in ret.get("stdout").strip("\r\n").split("\n")[-1]:
            raise ValueError(ret)
        command = f"{sys.executable} -m virtualenv --version"
        ret = standalone_methods.execute(command)
    elif stderr:
        raise RuntimeError(ret)

    if "virtualenv" not in ret.get("stdout") or "from" not in ret.get("stdout"):
        raise RuntimeError(ret)


def provision_venv(configs):
    """
    Provision new venv in the desired dir

    :return:
    """

    logger.info("Provisioning venv")

    if configs.get("venv_dir_path") is None:
        return True

    install_venv(configs)

    standalone_methods = get_standalone_methods(configs)
    venv_path = os.path.abspath(configs.get("venv_dir_path"))
    logger.info(f"Creating new venv in: '{venv_path}'")
    try:
        ret = standalone_methods.execute(f"{sys.executable} -m venv {venv_path}")
    except RuntimeError as inst_err:
        ensurepip_line = "The virtual environment was not created successfully because ensurepip is not"
        if ensurepip_line not in repr(inst_err):
            raise
        ret_tmp = standalone_methods.execute(f"{sys.executable} -m venv {venv_path}",
                                             ignore_on_error_callback=lambda err: ensurepip_line in repr(err))
        for line in ret_tmp["stdout"].split("\n"):
            line = line.strip()
            if line.startswith("apt install"):
                standalone_methods.execute("sudo " + line)
                ret = standalone_methods.execute(f"{sys.executable} -m venv {venv_path}")
                break
        else:
            raise RuntimeError(f"Was not able to find `apt install` in {ret_tmp}") from inst_err

    logger.info(ret)
    return True


def provision_horey_packages(configs):
    """
    Provision horey.h_packager and horey.pip_api packages in the venv or global python.
    Downloads the horey repo from github if missing.

    :return:
    """

    logger.info(f"Provisioning {BOOTSTRAP_HOREY_PACKAGES}")
    horey_parent_dir_path = configs.get("horey_parent_dir_path") or get_default_dir()
    if not os.path.isdir(os.path.join(horey_parent_dir_path, "horey")):
        file_path = os.path.join(horey_parent_dir_path, f"{GITHUB_BRANCH_NAME}.zip")
        download_https_file_requests(configs, file_path,
                                     f"https://github.com/AlexeyBeley/horey/archive/refs/heads/{GITHUB_BRANCH_NAME}.zip")
        with zipfile.ZipFile(file_path, 'r') as zip_ref:
            zip_ref.extractall(horey_parent_dir_path)
        shutil.copytree(os.path.join(horey_parent_dir_path, f"horey-{GITHUB_BRANCH_NAME}"),
                        os.path.join(horey_parent_dir_path, "horey"))

    standalone_methods = get_standalone_methods(configs)
    for requirement in BOOTSTRAP_HOREY_PACKAGES:
        if not standalone_methods.install_requirement_from_string(os.path.abspath(__file__), requirement):
            raise RuntimeError(f"Installation failed: {os.path.abspath(__file__)}, '{requirement}'")
    return standalone_methods


def bootstrap(configs):
    """
    Prepare the environment or venv.

    :return:
    """

    logger.info("Starting bootstrap")

    install_pip(configs)
    provision_venv(configs)
    install_requests(configs)
    install_setuptools(configs)
    install_wheel(configs)
    provision_horey_packages(configs)


def install(configs):
    """
    Run install

    :param configs:
    :return:
    """

    start = perf_counter()
    logger.info(f"Starting installation: {configs}")
    standalone_methods = get_standalone_methods(configs)
    force_reinstall = configs.get("force_reinstall")
    if force_reinstall is None:
        force_reinstall = False

    if requirement := configs.get("install"):
        # pylint: disable = simplifiable-if-expression
        break_system_packages = False if configs.get("venv_dir_path") else True
        response = standalone_methods.install_requirement_from_string(os.path.abspath(__file__), requirement,
                                                                      force_reinstall=force_reinstall,
                                                                      break_system_packages=break_system_packages)
        logger.info(f"Installation took {perf_counter() - start}")
        return response

    raise ValueError(f"Parameter 'install' must be valid: {configs}")


def copy_horey_dependencies(configs):
    """
    Copy horey package dependencies.

    :param configs:
    :return:
    """

    horey_dir_path = Path(configs.get("horey_parent_dir_path")) / "horey"
    dst_dir_path = Path(configs.get("dst_dir_path"))
    package_name = configs.get("package_name")
    standalone_methods = get_standalone_methods(configs)
    force = configs.get("force", False)
    return standalone_methods.copy_horey_package_required_packages_to_build_dir(package_name, dst_dir_path,
                                                                                horey_dir_path, force=force)


def main(argv=None):
    """
    Entrypoint. Console script `h_packager` calls sys.exit(main()) - errors raise, success exits with 0.

    :param argv: Command line arguments, sys.argv[1:] by default
    :return: 0
    """

    run(argv)
    return 0


def run(argv=None):
    """
    Parse the command line and run the command.

    :param argv: Command line arguments, sys.argv[1:] by default
    :return: The command's result
    """

    arguments = build_parser().parse_args(argv)
    configs = init_configuration(arguments)

    if arguments.command == COMMAND_COPY_HOREY_DEPENDENCIES:
        return copy_horey_dependencies(configs)

    if arguments.command == COMMAND_BOOTSTRAP:
        return bootstrap(configs)

    venv_path = configs.get("venv_dir_path")
    if venv_path and not os.path.isdir(venv_path):
        bootstrap(configs)
    return install(configs)


if __name__ == "__main__":
    logger.info(sys.argv)
    main()
