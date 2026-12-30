# h_packager

Manage horey packages: bootstrap a python environment (global or venv), install horey packages
from source code together with their dependencies, and copy the horey packages a package depends on.

The dependencies are read recursively from each package's `pyproject.toml` (`[project].dependencies`).

`h_packager.py` uses the standard library only, so it runs before anything is installed.
If `standalone_methods.py`, `requirement.py` and `package.py` are not available locally,
they are downloaded from the horey GitHub repository.

## Usage

From the source tree:

```bash
python h_packager/horey/h_packager/h_packager.py bootstrap --pip_api_configuration pip_api_configuration.py
python h_packager/horey/h_packager/h_packager.py install horey.package_horey --force_reinstall --pip_api_configuration pip_api_configuration.py
python h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --package_name package_horey --dst_dir_path /tmp/build_horey --pip_api_configuration pip_api_configuration.py
```

`bootstrap` installs `horey.h_packager` and `horey.pip_api` into the environment, after which the
`h_packager` command is available:

```bash
h_packager install horey.package_horey --pip_api_configuration pip_api_configuration.py
```

`install` bootstraps the venv first when `venv_dir_path` is configured and does not exist.

`pip_api/horey/pip_api/pip_api_make.py` is a deprecated shim: it translates its old flags
(`--install`, `--bootstrap`, `--copy_horey_dependencies`) to these commands.
