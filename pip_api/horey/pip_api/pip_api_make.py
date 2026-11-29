"""
Deprecated: use h_packager.

python h_packager/horey/h_packager/h_packager.py install horey.package_horey --pip_api_configuration config.py

This shim translates the old flags (--install, --bootstrap, --copy_horey_dependencies) to h_packager commands.
Standard library only - runs before anything is installed.

"""

import importlib
import os
import sys
import urllib.request

GITHUB_H_PACKAGER_URL = "https://raw.githubusercontent.com/AlexeyBeley/horey/main/h_packager/horey/h_packager/h_packager.py"


def load_h_packager():
    """
    Load h_packager.py from the horey repo this file is part of, or download it from github.

    :return:
    """

    this_dir_path = os.path.abspath(os.path.dirname(__file__))
    horey_repo_path = os.path.dirname(os.path.dirname(os.path.dirname(this_dir_path)))
    h_packager_dir_path = os.path.join(horey_repo_path, "h_packager", "horey", "h_packager")
    if not os.path.isfile(os.path.join(h_packager_dir_path, "h_packager.py")):
        h_packager_dir_path = os.path.join(this_dir_path, "h_packager_download")
        os.makedirs(h_packager_dir_path, exist_ok=True)
        urllib.request.urlretrieve(GITHUB_H_PACKAGER_URL, os.path.join(h_packager_dir_path, "h_packager.py"))

    sys.path.insert(0, h_packager_dir_path)
    try:
        return importlib.import_module("h_packager")
    finally:
        sys.path.remove(h_packager_dir_path)


def main():
    """
    Entrypoint

    :return:
    """

    h_packager = load_h_packager()
    argv = h_packager.translate_legacy_arguments(sys.argv[1:])
    h_packager.logger.warning(f"pip_api_make.py is deprecated, use: h_packager {' '.join(argv)}")
    return h_packager.main(argv)


if __name__ == "__main__":
    main()
