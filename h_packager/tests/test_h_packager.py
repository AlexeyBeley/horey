"""
Static method tests

"""

import os
import shutil
import sys
import pytest
this_dir = os.path.dirname(__file__)
horey_sub_path = os.path.abspath(os.path.join(os.path.dirname(this_dir), "horey"))
horey_parent_dir = os.path.dirname(os.path.dirname(os.path.dirname(horey_sub_path)))
sys.path.insert(0, os.path.join(horey_sub_path, "h_packager"))
# pylint: disable= wrong-import-position, import-error, no-member
import h_packager


# pylint: disable= missing-function-docstring


@pytest.fixture(name="tmp_dir_path")
def tmp_dir_path_fixture():
    tmp_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "tmp"))
    if os.path.isdir(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir)
    yield tmp_dir
    shutil.rmtree(tmp_dir)


@pytest.fixture(name="provisioned_venv_parent_dir_path")
def provisioned_parent_venv_dir_path_fixture(tmp_dir_path):
    h_packager.provision_venv({"venv_dir_path": tmp_dir_path})
    yield tmp_dir_path


@pytest.fixture(name="default_configs")
def default_configs_fixture():
    _default_configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap"]))
    if os.path.exists(_default_configs["venv_dir_path"]):
        shutil.rmtree(_default_configs["venv_dir_path"])
    os.makedirs(_default_configs["venv_dir_path"])
    yield _default_configs
    if os.path.exists(_default_configs["venv_dir_path"]):
        shutil.rmtree(_default_configs["venv_dir_path"])


@pytest.fixture(name="provisioned_venv_default_configs")
def provisioned_venv_default_configs_fixture(default_configs):
    shutil.rmtree(default_configs["venv_dir_path"])
    os.makedirs(default_configs["venv_dir_path"])
    h_packager.provision_venv(default_configs)
    yield default_configs
    shutil.rmtree(default_configs["venv_dir_path"])


@pytest.mark.done
def test_init_configuration_main():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] == {"horey.": os.path.abspath(os.path.dirname(os.path.dirname(this_dir)))}
    assert configs["venv_dir_path"] == os.path.abspath(os.path.join(this_dir, "venv"))


@pytest.mark.done
def test_init_configuration_main_1():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main_1.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] == {"horey.": os.path.abspath(os.path.dirname(os.path.dirname(this_dir)))}
    assert configs["venv_dir_path"] is None


@pytest.mark.done
def test_init_configuration_main_2():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main_2.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] is None
    assert configs["venv_dir_path"] == os.path.abspath(os.path.join(this_dir, "venv"))


@pytest.mark.done
def test_init_configuration_no_main():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_no_main.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] == {"horey.": os.path.abspath(os.path.dirname(os.path.dirname(this_dir)))}
    assert configs["venv_dir_path"] == os.path.abspath(os.path.join(this_dir, "venv"))


@pytest.mark.done
def test_init_configuration_no_main_1():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_no_main_1.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] == {"horey.": os.path.abspath(os.path.dirname(os.path.dirname(this_dir)))}
    assert configs["venv_dir_path"] is None


@pytest.mark.done
def test_init_configuration_no_main_2():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_no_main_2.py"))
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(["bootstrap", "--pip_api_configuration", pip_api_configuration_file_path]))
    assert configs["multi_package_repositories"] is None
    assert configs["venv_dir_path"] == os.path.abspath(os.path.join(this_dir, "venv"))


@pytest.mark.done
def test_download_https_file_requests_horey_file_from_remote_source_code(provisioned_venv_parent_dir_path):
    configs = {"venv_dir_path": provisioned_venv_parent_dir_path}
    file_path = os.path.join(provisioned_venv_parent_dir_path, "standalone_methods.py")
    h_packager.install_requests(configs)

    h_packager.download_https_file_requests(configs, file_path,
                                              "https://raw.githubusercontent.com/AlexeyBeley/horey/main/h_packager/horey/h_packager/standalone_methods.py")
    assert os.path.isfile(file_path)


@pytest.mark.done
def test_download_https_file_requests_horey_file_from_local_source_code(provisioned_venv_parent_dir_path):
    file_path = os.path.join(provisioned_venv_parent_dir_path, "standalone_methods.py")
    configs = {"venv_dir_path": provisioned_venv_parent_dir_path, "horey_parent_dir_path": horey_parent_dir}
    h_packager.install_requests(configs)
    h_packager.download_https_file_requests(configs, file_path,
                                              "https://raw.githubusercontent.com/AlexeyBeley/horey/main/h_packager/horey/h_packager/standalone_methods.py")
    assert os.path.isfile(file_path)


@pytest.mark.done
def test_download_https_file_urllib_horey_file(tmp_dir_path):
    file_path = os.path.join(tmp_dir_path, "standalone_methods.py")
    h_packager.download_https_file_urllib(file_path,
                                            "https://raw.githubusercontent.com/AlexeyBeley/horey/main/h_packager/horey/h_packager/standalone_methods.py")
    assert os.path.isfile(file_path)


@pytest.mark.done
def test_get_standalone_methods():
    standalone_methods = h_packager.get_standalone_methods({"horey_parent_dir_path": os.path.dirname(horey_sub_path)})
    assert standalone_methods is not None


@pytest.mark.done
def test_install_pip_global():
    assert h_packager.install_pip({"horey_parent_dir_path": os.path.dirname(horey_sub_path)})


@pytest.mark.done
def test_provision_venv(tmp_dir_path):
    assert h_packager.provision_venv({"venv_dir_path": tmp_dir_path})


@pytest.mark.done
def test_install_wheel_venv(provisioned_venv_parent_dir_path):
    assert h_packager.install_wheel({"venv_dir_path": provisioned_venv_parent_dir_path})


@pytest.mark.done
def test_install_wheel_global():
    assert h_packager.install_wheel({})


@pytest.mark.done
def test_install_setuptools_venv(provisioned_venv_parent_dir_path):
    assert h_packager.install_setuptools({"venv_dir_path": provisioned_venv_parent_dir_path})


@pytest.mark.done
def test_install_setuptools_global():
    assert h_packager.install_setuptools({})


@pytest.mark.done
def test_install_requests_venv_with_horey_parent_dir_path(provisioned_venv_parent_dir_path):
    config = {"venv_dir_path": provisioned_venv_parent_dir_path, "horey_parent_dir_path": horey_parent_dir}
    assert h_packager.install_requests(config)


@pytest.mark.done
def test_install_requests_global():
    config = {"horey_parent_dir_path": horey_parent_dir}
    assert h_packager.install_requests(config)


@pytest.mark.done
def test_install_requests_venv_download_horey(provisioned_venv_parent_dir_path):
    config = {"venv_dir_path": provisioned_venv_parent_dir_path}
    assert h_packager.install_requests(config)


@pytest.mark.done
def test_provision_horey_packages_venv_with_horey_parent_dir_path(provisioned_venv_parent_dir_path):
    config = {"horey_parent_dir_path": provisioned_venv_parent_dir_path,
              "multi_package_repositories": {"horey.": os.path.join(provisioned_venv_parent_dir_path, "horey")},
              "venv_dir_path": provisioned_venv_parent_dir_path}
    h_packager.install_wheel(config)
    h_packager.install_requests(config)

    standalone_methods = h_packager.provision_horey_packages(config)
    assert standalone_methods is not None


@pytest.mark.done
def test_provision_horey_packages_venv_without_horey_parent_dir_path(provisioned_venv_parent_dir_path):
    config = {"horey_parent_dir_path": provisioned_venv_parent_dir_path,
              "multi_package_repositories": {"horey.": os.path.join(provisioned_venv_parent_dir_path, "horey")},
              "venv_dir_path": provisioned_venv_parent_dir_path}
    h_packager.install_wheel(config)
    h_packager.install_requests(config)
    standalone_methods = h_packager.provision_horey_packages(config)
    assert standalone_methods is not None


@pytest.mark.done
def test_provision_horey_packages_global(tmp_dir_path):
    config = {"horey_parent_dir_path": tmp_dir_path,
              "multi_package_repositories": {"horey.": os.path.join(tmp_dir_path, "horey")},}
    standalone_methods = h_packager.provision_horey_packages(config)
    assert standalone_methods is not None


@pytest.mark.done
def test_default_configs_init_configuration_main(default_configs):
    base_dir = os.path.join(os.path.dirname(h_packager.__file__), h_packager.get_default_dir())
    assert os.path.isdir(base_dir)
    assert default_configs["venv_dir_path"] == base_dir
    assert default_configs["multi_package_repositories"] == {"horey.": os.path.join(base_dir, "horey")}
    assert default_configs["horey_parent_dir_path"] == base_dir


@pytest.mark.done
def test_default_configs_download_https_file_requests_horey_file_from_remote_source_code(default_configs,
                                                                                         provisioned_venv_default_configs):
    file_path = os.path.join(provisioned_venv_default_configs["venv_dir_path"], "standalone_methods.py")
    h_packager.install_requests(default_configs)

    h_packager.download_https_file_requests(default_configs, file_path,
                                              "https://raw.githubusercontent.com/AlexeyBeley/horey/main/h_packager/horey/h_packager/standalone_methods.py")
    assert os.path.isfile(file_path)


@pytest.mark.done
def test_default_configs_get_standalone_methods(default_configs):
    standalone_methods = h_packager.get_standalone_methods(default_configs)
    assert standalone_methods is not None


@pytest.mark.done
def test_default_configs_install_pip_global(default_configs):
    assert h_packager.install_pip(default_configs)


@pytest.mark.wip
def test_default_configs_install_pip_global_update(default_configs):
    h_packager.provision_venv(default_configs)
    stnd_ln = h_packager.get_standalone_methods(default_configs)
    stnd_ln.execute(f"{sys.executable} -m pip install --force-reinstall pip==22.0.2")
    assert h_packager.install_pip(default_configs)


@pytest.mark.done
def test_default_configs_provision_venv(default_configs):
    assert h_packager.provision_venv(default_configs)


@pytest.mark.done
def test_default_configs_install_wheel_venv(provisioned_venv_default_configs):
    assert h_packager.install_wheel(provisioned_venv_default_configs)


@pytest.mark.done
def test_default_configs_install_setuptools_venv(provisioned_venv_default_configs):
    assert h_packager.install_setuptools(provisioned_venv_default_configs)


@pytest.mark.done
def test_default_configs_install_requests_venv_with_horey_parent_dir_path(provisioned_venv_default_configs):
    assert h_packager.install_requests(provisioned_venv_default_configs)


@pytest.mark.done
def test_default_configs_install_requests_global(provisioned_venv_default_configs):
    provisioned_venv_default_configs["horey_parent_dir_path"] = horey_parent_dir
    provisioned_venv_default_configs["multi_package_repositories"] = {"horey.": os.path.join(horey_parent_dir, "horey")}
    assert h_packager.install_requests(provisioned_venv_default_configs)


@pytest.mark.done
def test_default_configs_install_requests_venv_download_horey(provisioned_venv_default_configs):
    assert h_packager.install_requests(provisioned_venv_default_configs)


@pytest.mark.done
def test_default_configs_provision_horey_packages_venv_with_horey_parent_dir_path(provisioned_venv_default_configs):
    provisioned_venv_default_configs["horey_parent_dir_path"] = horey_parent_dir
    provisioned_venv_default_configs["multi_package_repositories"] = {"horey.": os.path.join(horey_parent_dir, "horey")}

    h_packager.install_wheel(provisioned_venv_default_configs)
    h_packager.install_requests(provisioned_venv_default_configs)
    standalone_methods = h_packager.provision_horey_packages(provisioned_venv_default_configs)
    assert standalone_methods is not None


@pytest.mark.done
def test_default_configs_provision_horey_packages_venv_without_horey_parent_dir_path(provisioned_venv_default_configs):
    h_packager.install_wheel(provisioned_venv_default_configs)
    h_packager.install_requests(provisioned_venv_default_configs)
    standalone_methods = h_packager.provision_horey_packages(provisioned_venv_default_configs)
    assert standalone_methods is not None


@pytest.mark.done
def test_install_requirement_venv_force_reinstall_true():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main.py"))
    h_packager.main(h_packager.translate_legacy_arguments(f"--bootstrap --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))
    h_packager.main(h_packager.translate_legacy_arguments(f"--force_reinstall --install horey.docker_api --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))


@pytest.mark.done
def test_install_requirement_venv_force_reinstall_false():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main.py"))
    h_packager.main(h_packager.translate_legacy_arguments(f"--bootstrap --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))
    h_packager.main(h_packager.translate_legacy_arguments(f"--install horey.docker_api --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))


@pytest.mark.done
def test_install_requirement_global_force_reinstall_true():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main_1.py"))
    h_packager.main(h_packager.translate_legacy_arguments(f"--bootstrap --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))
    h_packager.main(h_packager.translate_legacy_arguments(f"--force_reinstall --install horey.docker_api --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))


@pytest.mark.done
def test_install_requirement_global_force_reinstall_false():
    pip_api_configuration_file_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "h_packager_configs", "pip_api_configuration_main_1.py"))
    h_packager.main(h_packager.translate_legacy_arguments(f"--bootstrap --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))
    h_packager.main(h_packager.translate_legacy_arguments(f"--install horey.docker_api --pip_api_configuration {pip_api_configuration_file_path}".split(" ")))


@pytest.mark.skip
def test_upgrade_requirement():
    pass


@pytest.mark.done
def test_build_parser_install():
    arguments = h_packager.build_parser().parse_args(
        ["install", "horey.package_horey", "--force_reinstall", "--pip_api_configuration", "config_horey.py"])
    assert arguments.command == "install"
    assert arguments.requirement == "horey.package_horey"
    assert arguments.force_reinstall is True
    assert arguments.pip_api_configuration == "config_horey.py"


@pytest.mark.done
def test_build_parser_copy_horey_dependencies():
    arguments = h_packager.build_parser().parse_args(
        ["copy_horey_dependencies", "--package_name", "package_horey", "--dst_dir_path", "/tmp/build_horey"])
    assert arguments.command == "copy_horey_dependencies"
    assert arguments.package_name == "package_horey"
    assert arguments.dst_dir_path == "/tmp/build_horey"
    assert arguments.force is False
    assert arguments.pip_api_configuration is None


@pytest.mark.done
def test_build_parser_requires_command():
    with pytest.raises(SystemExit):
        h_packager.build_parser().parse_args([])


@pytest.mark.done
@pytest.mark.parametrize("legacy, expected", [
    ("--install horey.package_horey --force_reinstall --pip_api_configuration config_horey.py",
     "install horey.package_horey --pip_api_configuration config_horey.py --force_reinstall"),
    ("--install=horey.package_horey --pip_api_configuration=config_horey.py",
     "install horey.package_horey --pip_api_configuration config_horey.py"),
    ("--bootstrap --pip_api_configuration config_horey.py",
     "bootstrap --pip_api_configuration config_horey.py"),
    ("--copy_horey_dependencies --pip_api_configuration config_horey.py --dst_dir_path /tmp/build_horey "
     "--package_name package_horey --force",
     "copy_horey_dependencies --pip_api_configuration config_horey.py --dst_dir_path /tmp/build_horey "
     "--package_name package_horey --force"),
    # pip_api_make precedence: copy_horey_dependencies > bootstrap > install. Irrelevant flags are dropped.
    ("--bootstrap --install horey.package_horey --force_reinstall", "bootstrap"),
])
def test_translate_legacy_arguments(legacy, expected):
    assert h_packager.translate_legacy_arguments(legacy.split(" ")) == expected.split(" ")


@pytest.mark.done
def test_translate_legacy_arguments_no_command():
    with pytest.raises(ValueError):
        h_packager.translate_legacy_arguments(["--pip_api_configuration", "config_horey.py"])


@pytest.mark.done
def test_init_configuration_install_sets_requirement():
    configs = h_packager.init_configuration(h_packager.build_parser().parse_args(
        ["install", "horey.package_horey", "--pip_api_configuration",
         os.path.join(this_dir, "h_packager_configs", "pip_api_configuration_main.py")]))
    assert configs["install"] == "horey.package_horey"
    assert configs["force_reinstall"] is False


@pytest.mark.done
def test_find_standalone_methods_file_from_repo():
    file_path = h_packager.find_standalone_methods_file(os.path.dirname(os.path.dirname(this_dir)), "/nonexistent_horey")
    assert file_path == os.path.join(horey_sub_path, "h_packager", "standalone_methods.py")


@pytest.mark.done
def test_find_standalone_methods_file_from_module_dir():
    file_path = h_packager.find_standalone_methods_file("/nonexistent_horey", "/nonexistent_horey")
    assert file_path == os.path.join(horey_sub_path, "h_packager", "standalone_methods.py")
