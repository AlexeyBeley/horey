"""
Testing horey.infrastructure_api AIAPI, AWS mocked.
"""

from pathlib import Path
from typing import Any
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from horey.infrastructure_api.ai_api import AIAPI
from horey.infrastructure_api.ai_api_configuration_policy import AIAPIConfigurationPolicy
from horey.infrastructure_api.cicd_api import CICDAPI

# pylint: disable= missing-function-docstring

HOREY_REPO_PATH = Path(__file__).resolve().parents[2]
DNS_ADDRESS = "mcp.horey.com"


def make_ai_api(mcp_packages: list[str] | str = "infrastructure_api", plugin_scripts_dir_path: Path | None = None
                ) -> AIAPI:
    environment_configuration = SimpleNamespace(environment_level="development", environment_level_abbr="dev",
                                                environment_name_abbr="horey", project_name_abbr="prj",
                                                private_hosted_zone_domain_name="horey.com", region="us-west-2",
                                                tags=[{"Key": "env", "Value": "dev-horey"}])
    configuration = AIAPIConfigurationPolicy()
    configuration.mcp_packages = mcp_packages
    configuration.mcp_plugin_scripts_dir_path = plugin_scripts_dir_path
    cicd_api = MagicMock()
    cicd_api.get_task_role_name.side_effect = lambda slug: f"role_development_{slug}"
    aws_api = SimpleNamespace(ecs_client=SimpleNamespace(account_id="123456789012"))
    return AIAPI(configuration, SimpleNamespace(configuration=environment_configuration, aws_api=aws_api),
                 cicd_api=cicd_api)


@pytest.mark.unit
def test_mcp_packages_from_string() -> None:
    assert make_ai_api("infrastructure_api, github_api").configuration.mcp_packages == ["infrastructure_api",
                                                                                         "github_api"]


@pytest.mark.unit
def test_mcp_packages_required() -> None:
    configuration = AIAPIConfigurationPolicy()
    with pytest.raises(configuration.UndefinedValueError):
        _ = configuration.mcp_packages


@pytest.mark.unit
def test_generate_names() -> None:
    ai_api = make_ai_api()
    assert ai_api.generate_mcp_dns_address("mcp") == DNS_ADDRESS
    with pytest.raises(ValueError, match="private_dns_prefix"):
        ai_api.generate_mcp_dns_address("")

    ai_api.generate_mcp_efs_component_names()
    assert ai_api.configuration.mcp_efs_security_group_name == "sg_dev-horey-mcp"
    assert ai_api.configuration.mcp_efs_access_point_name == "acp_dev-horey-mcp"
    assert ai_api.configuration.mcp_efs_file_system_name == "fs_dev-horey-mcp"
    assert ai_api.get_mcp_task_role_name() == "role_development_mcp"
    assert ai_api.get_mcp_task_execution_role_name() == "role_development_mcp-exec"


@pytest.mark.unit
def test_generate_mcp_environment_variables() -> None:
    env_vars = {item["name"]: item["value"] for item in
                make_ai_api("infrastructure_api,github_api").generate_mcp_environment_variables(DNS_ADDRESS)}
    assert env_vars == {
        "HOREY_MCP_HOST": "0.0.0.0",
        "HOREY_MCP_PORT": "8080",
        "HOREY_MCP_STREAMABLE_HTTP_PATH": "/mcp",
        "HOREY_MCP_CONFIGURATIONS_DIR_PATH": "/opt/horey/mcp/configurations",
        "HOREY_MCP_ALLOWED_HOSTS": "mcp.horey.com,mcp.horey.com:*,127.0.0.1:*,localhost:*",
    }


@pytest.mark.unit
def test_prepare_mcp_image_build_directory(tmp_path: Path) -> None:
    plugin_scripts_dir_path = tmp_path / "plugin_scripts_src"
    plugin_scripts_dir_path.mkdir()
    (plugin_scripts_dir_path / "10_plugin_horey.sh").write_text('uv pip install --python "${HOREY_MCP_PYTHON}" '
                                                                 '"$(dirname "$0")/plugin-horey"\n')
    ai_api = make_ai_api("infrastructure_api", plugin_scripts_dir_path=plugin_scripts_dir_path)
    ai_api.mcp_build_api.docker_build_directory = tmp_path / "build"

    build_dir_path = ai_api.prepare_mcp_image_build_directory(HOREY_REPO_PATH, 7)

    assert build_dir_path == tmp_path / "build"
    for package_name in ["mcp", "infrastructure_api", "aws_api", "h_packager"]:
        assert (build_dir_path / "horey" / package_name).is_dir(), package_name
    assert (build_dir_path / "plugin_scripts" / "10_plugin_horey.sh").is_file()
    assert (build_dir_path / "build_metadata.json").read_text() == '{"commit": null, "build": "7"}'

    dockerfile = (build_dir_path / "Dockerfile").read_text()
    assert dockerfile.startswith("FROM python:3.14-slim-trixie\n")
    instructions = [line for line in dockerfile.splitlines() if line and not line.startswith(("#", " "))]
    copy_horey = instructions.index("COPY horey /horey")
    install_mcp = instructions.index("RUN python /horey/h_packager/horey/h_packager/h_packager.py install horey.mcp "
                                     "--pip_api_configuration /horey/pip_api_docker_configuration.py")
    assert not [instruction for instruction in instructions
                if "h_packager.py install" in instruction and "horey.mcp " not in instruction]
    plugins = instructions.index("COPY plugin_scripts /opt/horey/mcp/plugin_scripts")
    assert copy_horey < install_mcp < plugins

    mcp_pyproject = (build_dir_path / "horey" / "mcp" / "pyproject.toml").read_text()
    assert '    "horey.infrastructure_api>=' in mcp_pyproject
    assert "horey.infrastructure_api" not in (HOREY_REPO_PATH / "mcp" / "pyproject.toml").read_text()
    assert instructions[copy_horey + 1] == "COPY build_metadata.json /build_metadata.json"
    assert "ENV HOREY_MCP_CONFIGURATIONS_DIR_PATH=/opt/horey/mcp/configurations" in instructions
    assert "WORKDIR /opt/horey/mcp" in instructions
    assert instructions[-1] == 'ENTRYPOINT ["python", "-m", "horey.mcp.mcp_server"]'


@pytest.mark.unit
def test_prepare_mcp_image_build_directory_without_plugins(tmp_path: Path) -> None:
    ai_api = make_ai_api("mcp")
    ai_api.mcp_build_api.docker_build_directory = tmp_path / "build"
    dockerfile = (ai_api.prepare_mcp_image_build_directory(HOREY_REPO_PATH, 0) / "Dockerfile").read_text()
    assert "plugin_scripts" not in dockerfile
    assert dockerfile.count("install horey.") == 1


def make_mocked_ecs_api(ai_api: AIAPI) -> MagicMock:
    ecs_api = MagicMock()
    ecs_api.configuration.ecr_repository_name = "repo_prj-dev-horey_mcp"
    ecs_api.configuration.service_private_target_group_name = "tg-prvt-prj-dev-horey-mcp"
    ecs_api.get_next_build_number.return_value = 3
    ecs_api.build_api.run_build_and_upload_image_routine.return_value = SimpleNamespace(
        tags=["123456789012.dkr.ecr.us-west-2.amazonaws.com/repo_prj-dev-horey_mcp:build_4"])
    ecs_api.provision_private_service_load_balancing.return_value = SimpleNamespace(dns_name="alb.horey.com")
    ai_api._mcp_ecs_api = ecs_api  # pylint: disable=protected-access
    return ecs_api


@pytest.mark.unit
def test_provision_ecs_mcp() -> None:
    ai_api = make_ai_api("infrastructure_api")
    ecs_api = make_mocked_ecs_api(ai_api)
    cicd_api = ai_api.cicd_api
    cicd_api.generate_jenkins_master_volume_and_mount_configuration.return_value = (["volume-horey"],
                                                                                    ["mount-point-horey"])
    cicd_api.iam_api.get_role.side_effect = lambda name: SimpleNamespace(arn=f"arn:aws:iam::123456789012:role/{name}")
    task_definition = ecs_api.generate_ecs_task_definition.return_value

    ai_api.provision_ecs_mcp("mcp", branch_name="branch-horey")

    ecs_api.provision_private_service_load_balancing.assert_called_once_with(dns_address=DNS_ADDRESS)
    cicd_api.dns_api.provision_record.assert_called_once_with(
        DNS_ADDRESS, "alb.horey.com", cicd_api.dns_api.find_appropriate_hosted_zone.return_value)
    cicd_api.provision_master_efs_file_system.assert_called_once_with("fs_dev-horey-mcp")
    cicd_api.provision_master_efs_access_point.assert_called_once_with(
        cicd_api.provision_master_efs_file_system.return_value.id, "acp_dev-horey-mcp",
        root_directory_path="/configurations")
    cicd_api.ec2_api.get_security_group.assert_called_once_with("sg_dev-horey-mcp")
    assert cicd_api.ec2_api.security_group_add_rule.call_args.kwargs == {
        "source_group": ecs_api.provision_service_security_group.return_value, "port_range": (2049, 2049)}

    role_kwargs = cicd_api.iam_api.provision_role.call_args.kwargs
    assert role_kwargs["role_name"] == "role_development_mcp"
    assert role_kwargs["policies"] == [cicd_api.generate_ssm_task_role_inline_policy.return_value]
    ecs_api.provision_task_execution_role.assert_called_once_with(role_name="role_development_mcp-exec",
                                                                  policies=[])

    ecs_api.build_api.run_build_and_upload_image_routine.assert_called_once_with("branch-horey", 3)
    ecs_api.generate_ecs_task_definition.assert_called_once_with(
        "123456789012.dkr.ecr.us-west-2.amazonaws.com/repo_prj-dev-horey_mcp:build_4", slug="mcp",
        requires_compatibilities=["FARGATE"])
    assert cicd_api.generate_jenkins_master_volume_and_mount_configuration.call_args.args[2] == \
        "/opt/horey/mcp/configurations"
    task_definition.set_storage.assert_called_once_with(volumes=["volume-horey"], mount_points=["mount-point-horey"])
    task_definition.set_roles.assert_called_once_with(
        task_role="arn:aws:iam::123456789012:role/role_development_mcp",
        execution_role="arn:aws:iam::123456789012:role/role_development_mcp-exec")
    task_definition.set_ports.assert_called_once_with(container_port=8080, host_port=8080)
    task_definition.set_environment_variables.assert_called_once_with(
        ai_api.generate_mcp_environment_variables(DNS_ADDRESS))
    cicd_api.loadbalancer_api.get_targetgroup.assert_called_once_with("tg-prvt-prj-dev-horey-mcp")
    ecs_api.provision_ecs_service.assert_called_once_with(
        task_definition, target_groups=[cicd_api.loadbalancer_api.get_targetgroup.return_value])


@pytest.mark.unit
def test_provision_ecs_mcp_custom_task_role_policies() -> None:
    ai_api = make_ai_api()
    make_mocked_ecs_api(ai_api)
    ai_api.provision_ecs_mcp_infrastructure("mcp", task_role_policies=["policy-horey"],
                                            task_role_managed_policies_arns=["arn:aws:iam::aws:policy/horey"])
    role_kwargs = ai_api.cicd_api.iam_api.provision_role.call_args.kwargs
    assert role_kwargs["policies"] == ["policy-horey"]
    assert role_kwargs["managed_policies_arns"] == ["arn:aws:iam::aws:policy/horey"]
    ai_api.cicd_api.generate_ssm_task_role_inline_policy.assert_not_called()


@pytest.mark.unit
def test_update_ecs_mcp_image_not_in_repository() -> None:
    ai_api = make_ai_api()
    ecs_api = make_mocked_ecs_api(ai_api)
    ecs_api.build_api.run_build_and_upload_image_routine.return_value = SimpleNamespace(tags=["other-horey:1"])
    with pytest.raises(ValueError, match="repo_prj-dev-horey_mcp"):
        ai_api.update_ecs_mcp("mcp")


def make_google_oauth_ai_api() -> AIAPI:
    ai_api = make_ai_api()
    ai_api.configuration.mcp_google_oauth_client_id = "client-horey.apps.googleusercontent.com"
    ai_api.configuration.mcp_google_oauth_client_secret_name = "secret-horey"
    ai_api.configuration.mcp_google_oauth_allowed_domains = ["horey.com"]
    return ai_api


@pytest.mark.unit
def test_generate_mcp_environment_variables_google_oauth() -> None:
    env_vars = {item["name"]: item["value"] for item in
                make_google_oauth_ai_api().generate_mcp_environment_variables(DNS_ADDRESS)}
    assert env_vars["HOREY_MCP_PUBLIC_URL"] == "https://mcp.horey.com"
    assert env_vars["HOREY_MCP_GOOGLE_OAUTH_CLIENT_ID"] == "client-horey.apps.googleusercontent.com"
    assert env_vars["HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS"] == "horey.com"
    assert env_vars["HOREY_MCP_GOOGLE_OAUTH_ALLOWED_EMAILS"] == ""
    assert "HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET" not in env_vars


@pytest.mark.unit
def test_generate_mcp_environment_variables_google_oauth_requires_secret() -> None:
    ai_api = make_google_oauth_ai_api()
    ai_api.configuration.mcp_google_oauth_client_secret_name = None
    with pytest.raises(ValueError, match="mcp_google_oauth_client_secret_name"):
        ai_api.generate_mcp_environment_variables(DNS_ADDRESS)


@pytest.mark.unit
def test_provision_ecs_mcp_google_oauth() -> None:
    ai_api = make_google_oauth_ai_api()
    ecs_api = make_mocked_ecs_api(ai_api)
    ai_api.cicd_api.generate_jenkins_master_volume_and_mount_configuration.return_value = (["volume-horey"],
                                                                                           ["mount-point-horey"])
    task_definition = ecs_api.generate_ecs_task_definition.return_value
    task_definition.container_definitions = [{}]

    ai_api.provision_ecs_mcp("mcp")

    secret_arn = "arn:aws:secretsmanager:us-west-2:123456789012:secret:secret-horey"
    policies = ecs_api.provision_task_execution_role.call_args.kwargs["policies"]
    assert [policy.name for policy in policies] == ["inline_secrets"]
    assert policies[0].document["Statement"][0]["Action"] == ["secretsmanager:GetSecretValue"]
    assert policies[0].document["Statement"][0]["Resource"] == [f"{secret_arn}-*"]
    assert task_definition.container_definitions[0]["secrets"] == [
        {"name": "HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET", "valueFrom": secret_arn}]


def make_efs_access_point_cicd_api(existing_root_directory_path: str | None) -> SimpleNamespace:
    """
    CICDAPI self for provision_master_efs_access_point: the EFS client creates the access point, or finds
    an existing one with existing_root_directory_path.
    """

    def provision_access_point(access_point: Any) -> bool:
        if existing_root_directory_path is not None:
            access_point.root_directory = {"Path": existing_root_directory_path}
        return True

    efs_client = SimpleNamespace(provision_access_point=provision_access_point)
    environment_api = SimpleNamespace(region="us-west-2", configuration=SimpleNamespace(tags=[]),
                                      aws_api=SimpleNamespace(efs_client=efs_client))
    return SimpleNamespace(environment_api=environment_api)


@pytest.mark.unit
def test_provision_master_efs_access_point_root_directory() -> None:
    cicd_api = make_efs_access_point_cicd_api(None)
    access_point = CICDAPI.provision_master_efs_access_point(cicd_api, "fs-horey", "acp-horey")
    assert access_point.root_directory["Path"] == "/"
    access_point = CICDAPI.provision_master_efs_access_point(cicd_api, "fs-horey", "acp-horey",
                                                             root_directory_path="/configurations")
    assert access_point.root_directory == {"Path": "/configurations",
                                           "CreationInfo": {"OwnerUid": 1000, "OwnerGid": 1000, "Permissions": "755"}}
    assert access_point.file_system_id == "fs-horey"


@pytest.mark.unit
def test_provision_master_efs_access_point_existing_root_directory_differs() -> None:
    cicd_api = make_efs_access_point_cicd_api("/")
    with pytest.raises(ValueError, match="root directory is '/', expected '/configurations'"):
        CICDAPI.provision_master_efs_access_point(cicd_api, "fs-horey", "acp-horey",
                                                  root_directory_path="/configurations")
    access_point = CICDAPI.provision_master_efs_access_point(cicd_api, "fs-horey", "acp-horey")
    assert access_point.root_directory == {"Path": "/"}


# Okta OAuth and mcp_public_url

OKTA_SECRET_ARN = "arn:aws:secretsmanager:us-west-2:123456789012:secret:secret-horey-okta"
OKTA_KEYS = ("HOREY_MCP_AUTH_PROVIDER", "HOREY_MCP_PUBLIC_URL", "HOREY_MCP_OKTA_ISSUER", "HOREY_MCP_OKTA_CLIENT_ID",
             "HOREY_MCP_OKTA_ALLOWED_GROUPS")


def make_okta_oauth_ai_api() -> AIAPI:
    ai_api = make_ai_api()
    ai_api.configuration.mcp_okta_issuer = "https://org-horey.okta.com"
    ai_api.configuration.mcp_okta_client_id = "client-horey"
    ai_api.configuration.mcp_okta_client_secret_name = "secret-horey-okta"
    ai_api.configuration.mcp_okta_allowed_groups = ["group-horey"]
    return ai_api


def env_vars_of(ai_api: AIAPI) -> dict[str, str]:
    return {item["name"]: item["value"] for item in ai_api.generate_mcp_environment_variables(DNS_ADDRESS)}


@pytest.mark.unit
def test_generate_mcp_environment_variables_okta_oauth() -> None:
    env_vars = env_vars_of(make_okta_oauth_ai_api())
    assert {key: env_vars[key] for key in OKTA_KEYS} == {
        "HOREY_MCP_AUTH_PROVIDER": "okta",
        "HOREY_MCP_PUBLIC_URL": "https://mcp.horey.com",
        "HOREY_MCP_OKTA_ISSUER": "https://org-horey.okta.com",
        "HOREY_MCP_OKTA_CLIENT_ID": "client-horey",
        "HOREY_MCP_OKTA_ALLOWED_GROUPS": "group-horey",
    }
    assert "HOREY_MCP_OKTA_CLIENT_SECRET" not in env_vars
    assert "HOREY_MCP_OKTA_REQUIRED_AMR" not in env_vars
    assert not [key for key in env_vars if "GOOGLE" in key]
    assert env_vars["HOREY_MCP_ALLOWED_HOSTS"] == "mcp.horey.com,mcp.horey.com:*,127.0.0.1:*,localhost:*"


@pytest.mark.unit
def test_generate_mcp_environment_variables_okta_oauth_options() -> None:
    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_okta_required_amr = "mfa"
    ai_api.configuration.mcp_okta_allowed_groups = "group-horey, group-horey-admins"
    env_vars = env_vars_of(ai_api)
    assert env_vars["HOREY_MCP_OKTA_REQUIRED_AMR"] == "mfa"
    assert env_vars["HOREY_MCP_OKTA_ALLOWED_GROUPS"] == "group-horey,group-horey-admins"


@pytest.mark.unit
def test_mcp_public_url_with_port() -> None:
    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_public_url = "https://mcp.horey.com:1443/"
    env_vars = env_vars_of(ai_api)
    assert env_vars["HOREY_MCP_PUBLIC_URL"] == "https://mcp.horey.com:1443"
    # mcp.horey.com:1443 is covered by mcp.horey.com:*
    assert env_vars["HOREY_MCP_ALLOWED_HOSTS"] == "mcp.horey.com,mcp.horey.com:*,127.0.0.1:*,localhost:*"


@pytest.mark.unit
def test_mcp_public_url_other_host() -> None:
    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_public_url = "https://mcp-forward.horey.com:1443"
    env_vars = env_vars_of(ai_api)
    assert env_vars["HOREY_MCP_PUBLIC_URL"] == "https://mcp-forward.horey.com:1443"
    assert env_vars["HOREY_MCP_ALLOWED_HOSTS"] == ("mcp.horey.com,mcp.horey.com:*,127.0.0.1:*,localhost:*,"
                                                   "mcp-forward.horey.com,mcp-forward.horey.com:1443")
    ai_api.configuration.mcp_public_url = "https://mcp-forward.horey.com"
    assert env_vars_of(ai_api)["HOREY_MCP_ALLOWED_HOSTS"].endswith(",localhost:*,mcp-forward.horey.com")


@pytest.mark.unit
def test_mcp_public_url_google_oauth() -> None:
    ai_api = make_google_oauth_ai_api()
    ai_api.configuration.mcp_public_url = "https://mcp.horey.com:1443"
    assert env_vars_of(ai_api)["HOREY_MCP_PUBLIC_URL"] == "https://mcp.horey.com:1443"


@pytest.mark.unit
@pytest.mark.parametrize("public_url", ["http://mcp.horey.com:1443", "https://mcp.horey.com:1443/mcp",
                                        "https://mcp.horey.com?x=1", "https://mcp.horey.com#x", "mcp.horey.com",
                                        "https://user-horey:pass@mcp.horey.com", "https://mcp.horey.com:port"])
def test_mcp_public_url_invalid(public_url: str) -> None:
    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_public_url = public_url
    with pytest.raises(ValueError, match="mcp_public_url must be https://<host>"):
        ai_api.generate_mcp_environment_variables(DNS_ADDRESS)


@pytest.mark.unit
@pytest.mark.parametrize("name, value, error", [
    ("mcp_okta_issuer", None, "mcp_okta_issuer must be set"),
    ("mcp_okta_issuer", "http://org-horey.okta.com", "mcp_okta_issuer must be set"),
    ("mcp_okta_client_secret_name", None, "mcp_okta_client_secret_name must be set"),
    ("mcp_okta_allowed_groups", None, "mcp_okta_allowed_groups must be set"),
    ("mcp_okta_allowed_groups", [], "mcp_okta_allowed_groups must be set"),
])
def test_okta_oauth_required_settings(name: str, value: Any, error: str) -> None:
    ai_api = make_okta_oauth_ai_api()
    setattr(ai_api.configuration, name, value)
    with pytest.raises(ValueError, match=error):
        ai_api.generate_mcp_environment_variables(DNS_ADDRESS)


@pytest.mark.unit
def test_okta_allowed_groups_reject_commas() -> None:
    with pytest.raises(ValueError, match="must not contain ','"):
        make_okta_oauth_ai_api().configuration.mcp_okta_allowed_groups = ["group-horey,group-horey-admins"]


@pytest.mark.unit
def test_google_and_okta_oauth_rejected() -> None:
    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_google_oauth_client_id = "client-horey.apps.googleusercontent.com"
    ai_api.configuration.mcp_google_oauth_client_secret_name = "secret-horey"
    with pytest.raises(ValueError, match="configure either Google or Okta OAuth for the MCP server, not both"):
        ai_api.generate_mcp_environment_variables(DNS_ADDRESS)


@pytest.mark.unit
def test_provision_ecs_mcp_okta_oauth() -> None:
    ai_api = make_okta_oauth_ai_api()
    ecs_api = make_mocked_ecs_api(ai_api)
    ai_api.cicd_api.generate_jenkins_master_volume_and_mount_configuration.return_value = (["volume-horey"],
                                                                                           ["mount-point-horey"])
    task_definition = ecs_api.generate_ecs_task_definition.return_value
    task_definition.container_definitions = [{}]

    ai_api.provision_ecs_mcp("mcp")

    policies = ecs_api.provision_task_execution_role.call_args.kwargs["policies"]
    assert [policy.name for policy in policies] == ["inline_secrets"]
    assert policies[0].document["Statement"][0]["Action"] == ["secretsmanager:GetSecretValue"]
    assert policies[0].document["Statement"][0]["Resource"] == [f"{OKTA_SECRET_ARN}-*"]
    assert task_definition.container_definitions[0]["secrets"] == [
        {"name": "HOREY_MCP_OKTA_CLIENT_SECRET", "valueFrom": OKTA_SECRET_ARN}]
    env_vars = {item["name"]: item["value"] for item in task_definition.set_environment_variables.call_args.args[0]}
    assert env_vars["HOREY_MCP_AUTH_PROVIDER"] == "okta"


@pytest.mark.unit
def test_mcp_secrets_both_configured() -> None:
    """
    Migration: both secrets readable while the client id moves from Google to Okta.
    """

    ai_api = make_okta_oauth_ai_api()
    ai_api.configuration.mcp_google_oauth_client_secret_name = "secret-horey"
    google_arn = "arn:aws:secretsmanager:us-west-2:123456789012:secret:secret-horey"
    assert ai_api.generate_mcp_container_secrets() == [
        {"name": "HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET", "valueFrom": google_arn},
        {"name": "HOREY_MCP_OKTA_CLIENT_SECRET", "valueFrom": OKTA_SECRET_ARN}]
    policies = ai_api.generate_mcp_task_execution_role_inline_policies()
    assert policies[0].document["Statement"][0]["Resource"] == [f"{google_arn}-*", f"{OKTA_SECRET_ARN}-*"]
    assert ai_api.generate_mcp_google_oauth_client_secret_arn() == google_arn


@pytest.mark.unit
def test_provision_ecs_mcp_without_oauth_sets_no_secrets() -> None:
    ai_api = make_ai_api()
    ecs_api = make_mocked_ecs_api(ai_api)
    ai_api.cicd_api.generate_jenkins_master_volume_and_mount_configuration.return_value = ([], [])
    task_definition = ecs_api.generate_ecs_task_definition.return_value
    task_definition.container_definitions = [{}]
    ai_api.provision_ecs_mcp("mcp")
    assert "secrets" not in task_definition.container_definitions[0]
    assert not ai_api.generate_mcp_task_execution_role_inline_policies()
