"""
AI infrastructure: the horey MCP server as an ECS service.

The MCP server is provisioned the way CICDAPI provisions the Jenkins master, reusing its components:
a Fargate service in the management cluster behind the private load balancer, with a DNS record, its configuration
files on EFS, a task role and an ECR repository.

The MCP clients log in with Google (mcp_google_oauth_*) or Okta (mcp_okta_*), or the server has no authentication.
mcp_public_url is the URL they reach it by: the OAuth issuer and the base of the redirect URIs.

"""

import json
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from horey.aws_api.aws_services_entities.iam_policy import IamPolicy
from horey.h_logger import get_logger
from horey.infrastructure_api.ai_api_configuration_policy import AIAPIConfigurationPolicy
from horey.infrastructure_api.build_api import BuildAPI, BuildAPIConfigurationPolicy
from horey.infrastructure_api.cicd_api import CICDAPI
from horey.infrastructure_api.cicd_api_configuration_policy import CICDAPIConfigurationPolicy
from horey.infrastructure_api.ecs_api import ECSAPI, ECSAPIConfigurationPolicy
from horey.infrastructure_api.environment_api import EnvironmentAPI
from horey.pip_api.pip_api import StandaloneMethods

logger = get_logger()


class AIAPI:
    """
    Manage AI infrastructure.

    """

    MCP_CONTAINER_PORT = 8080
    MCP_HEALTH_CHECK_PATH = "/health"
    MCP_STREAMABLE_HTTP_PATH = "/mcp"
    MCP_CONFIGURATIONS_DIR_PATH = "/opt/horey/mcp/configurations"
    # The configurations EFS directory mounted as MCP_CONFIGURATIONS_DIR_PATH: the access point root.
    MCP_EFS_CONFIGURATIONS_DIR_PATH = "/configurations"
    MCP_PLUGIN_SCRIPTS_DIR_NAME = "plugin_scripts"
    MCP_BASE_IMAGE = "python:3.14-slim-trixie"

    def __init__(self, configuration: AIAPIConfigurationPolicy, environment_api: EnvironmentAPI, cicd_api=None):
        """

        :param configuration:
        :param environment_api:
        :param cicd_api: CICDAPI sharing the environment components. Default: a new one.
        """

        self.configuration = configuration
        self.environment_api = environment_api
        self._cicd_api = cicd_api
        self._mcp_ecs_api = None
        self._mcp_build_api = None

    @property
    def cicd_api(self) -> CICDAPI:
        """
        Standard.

        :return:
        """

        if self._cicd_api is None:
            self._cicd_api = CICDAPI(CICDAPIConfigurationPolicy(), self.environment_api)
        return self._cicd_api

    @property
    def mcp_build_api(self) -> BuildAPI:
        """
        Builds the MCP server image from the horey repository.
        Not CICDAPI.hagent_build_api: its image build directory callback is replaced by the Jenkins master one.

        :return:
        """

        if self._mcp_build_api is None:
            build_api = BuildAPI(configuration=BuildAPIConfigurationPolicy(), environment_api=self.environment_api)
            build_api.git_api = build_api.horey_git_api
            build_api.prepare_docker_image_build_directory = self.prepare_mcp_image_build_directory
            self._mcp_build_api = build_api
        return self._mcp_build_api

    @property
    def mcp_ecs_api(self) -> ECSAPI:
        """
        ECS API of the MCP service, in the Jenkins master cluster.

        :return:
        """

        if self._mcp_ecs_api is None:
            environment_configuration = self.environment_api.configuration
            ecs_api_configuration = ECSAPIConfigurationPolicy()
            ecs_api_configuration.service_name = self.configuration.mcp_service_name
            ecs_api_configuration.slug = self.configuration.mcp_service_name
            ecs_api = ECSAPI(ecs_api_configuration, self.environment_api)

            ecs_api_configuration.ecs_task_definition_cpu_reservation = 1024
            ecs_api_configuration.ecs_task_definition_memory_reservation = 2048
            # One replica: the OAuth tokens (Google, Okta) live in the server process, a second task would not
            # know them.
            ecs_api_configuration.autoscaling_max_capacity = 1
            ecs_api_configuration.network_mode = "awsvpc"
            ecs_api_configuration.target_group_protocol = "HTTP"
            ecs_api_configuration.health_check_path = self.MCP_HEALTH_CHECK_PATH
            ecs_api_configuration.cluster_name = f"{environment_configuration.project_name_abbr}-" \
                                                 f"{environment_configuration.environment_level_abbr}-" \
                                                 f"{environment_configuration.environment_name_abbr}"
            # pylint: disable=protected-access
            ecs_api_configuration._container_definition_port_mappings = [
                {
                    "containerPort": self.MCP_CONTAINER_PORT,
                    "hostPort": self.MCP_CONTAINER_PORT,
                    "protocol": "tcp",
                },
            ]

            # One replica, see autoscaling_max_capacity.
            ecs_api_configuration.task_definition_desired_count = 1
            ecs_api_configuration.launch_type = "FARGATE"
            ecs_api_configuration.kill_old_containers = True

            ecs_api.set_ecr_repository_name()
            ecs_api.set_log_group_name()

            ecs_api.build_api = self.mcp_build_api
            ecs_api.build_api.configuration.docker_repository_uri = \
                f"{self.environment_api.aws_api.ecs_client.account_id}.dkr.ecr." \
                f"{ecs_api_configuration.ecr_repository_region}.amazonaws.com/{ecs_api_configuration.ecr_repository_name}"
            ecs_api.set_ecs_task_definition_family()

            self._mcp_ecs_api = ecs_api
        return self._mcp_ecs_api

    def generate_mcp_dns_address(self, private_dns_prefix):
        """
        MCP server address in the private hosted zone.

        :param private_dns_prefix:
        :return:
        """

        if not private_dns_prefix:
            raise ValueError("private_dns_prefix was not set")
        return f"{private_dns_prefix}.{self.environment_api.configuration.private_hosted_zone_domain_name}"

    def generate_mcp_efs_component_names(self):
        """
        Generate the MCP configurations EFS names:
                mcp_efs_security_group_name
                mcp_efs_access_point_name
                mcp_efs_file_system_name

        :return:
        """

        suffix = f"{self.environment_api.configuration.environment_level_abbr}" \
                 f"-{self.environment_api.configuration.environment_name_abbr}-{self.configuration.mcp_service_name}"
        self.configuration.mcp_efs_security_group_name = f"sg_{suffix}"
        self.configuration.mcp_efs_access_point_name = f"acp_{suffix}"
        self.configuration.mcp_efs_file_system_name = f"fs_{suffix}"

    def get_mcp_task_role_name(self):
        """
        Role the MCP server tools access AWS with.

        :return:
        """

        return self.cicd_api.get_task_role_name(self.configuration.mcp_service_name)

    def get_mcp_task_execution_role_name(self):
        """
        Role ECS pulls the image and writes the logs with.

        :return:
        """

        return self.cicd_api.get_task_role_name(f"{self.configuration.mcp_service_name}-exec")

    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def provision_ecs_mcp(self, private_dns_prefix, branch_name=None, task_role_policies=None,
                          task_role_managed_policies_arns=None):
        """
        Provision the horey MCP server as an ECS service, like CICDAPI.provision_jenkins_master.

        Private only. Without mcp_google_oauth_client_id or mcp_okta_client_id the MCP server has no authentication,
        anything reaching it can call every tool with the task role permissions. With one of them, the clients log in
        with Google or Okta (only members of mcp_okta_allowed_groups). mcp_public_url is the URL the clients reach
        the server by, default https://<address>.

        :param private_dns_prefix: the server address is <prefix>.<private hosted zone>,
            clients connect to https://<address>/mcp.
        :param branch_name: horey repository branch the image is built from. Default: the default branch.
        :param task_role_policies: IamPolicy list, the AWS permissions of the MCP tools.
            Default: SSM messages only (ECS exec), the tools accessing AWS get AccessDenied.
        :param task_role_managed_policies_arns: managed policies attached to the task role.
        :return: ECS service.
        """

        self.provision_ecs_mcp_infrastructure(private_dns_prefix, task_role_policies=task_role_policies,
                                              task_role_managed_policies_arns=task_role_managed_policies_arns)
        return self.update_ecs_mcp(private_dns_prefix, branch_name=branch_name)

    def provision_ecs_mcp_infrastructure(self, private_dns_prefix, task_role_policies=None,
                                         task_role_managed_policies_arns=None):
        """
        Log group, security groups, cluster, private load balancing with DNS record, configurations EFS,
        task and execution roles, ECR repository.

        :param private_dns_prefix:
        :param task_role_policies:
        :param task_role_managed_policies_arns:
        :return:
        """

        dns_address = self.generate_mcp_dns_address(private_dns_prefix)

        self.mcp_ecs_api.provision_log_group()
        service_security_group = self.mcp_ecs_api.provision_service_security_group()
        self.mcp_ecs_api.provision_cluster()

        load_balancer = self.mcp_ecs_api.provision_private_service_load_balancing(dns_address=dns_address)
        hosted_zone = self.cicd_api.dns_api.find_appropriate_hosted_zone(dns_address=dns_address)
        self.cicd_api.dns_api.provision_record(dns_address, load_balancer.dns_name, hosted_zone)

        self.provision_mcp_efs()
        self.cicd_api.ec2_api.security_group_add_rule(
            self.cicd_api.ec2_api.get_security_group(self.configuration.mcp_efs_security_group_name),
            source_group=service_security_group, port_range=(2049, 2049))

        assume_role_policy_document = json.dumps({
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "",
                    "Effect": "Allow",
                    "Principal": {
                        "Service": "ecs-tasks.amazonaws.com"
                    },
                    "Action": "sts:AssumeRole"
                }
            ]
        })
        policies = task_role_policies if task_role_policies is not None else \
            [self.cicd_api.generate_ssm_task_role_inline_policy()]
        self.cicd_api.iam_api.provision_role(policies=policies,
                                             managed_policies_arns=task_role_managed_policies_arns,
                                             role_name=self.get_mcp_task_role_name(),
                                             assume_role_policy=assume_role_policy_document,
                                             description="horey MCP server tools AWS access")

        exec_role = self.mcp_ecs_api.provision_task_execution_role(
            role_name=self.get_mcp_task_execution_role_name(),
            policies=self.generate_mcp_task_execution_role_inline_policies())
        policy_text = self.cicd_api.iam_api.generate_ecr_repository_policy(ecs_task_execution_role=exec_role)
        self.mcp_ecs_api.provision_ecr_repository(repository_policy=policy_text)
        return True

    def provision_mcp_efs(self):
        """
        EFS file system holding the MCP server configuration files, mounted in all the private subnets.
        The container sees its MCP_EFS_CONFIGURATIONS_DIR_PATH directory (the access point root), not the file
        system root.

        :return: volumes, mount points
        """

        self.generate_mcp_efs_component_names()
        efs_security_group = self.cicd_api.ec2_api.provision_security_group(
            name=self.configuration.mcp_efs_security_group_name)
        file_system = self.cicd_api.provision_master_efs_file_system(self.configuration.mcp_efs_file_system_name)
        access_point = self.cicd_api.provision_master_efs_access_point(
            file_system.id, self.configuration.mcp_efs_access_point_name,
            root_directory_path=self.MCP_EFS_CONFIGURATIONS_DIR_PATH)
        self.cicd_api.provision_efs_mount_targets(file_system.id, efs_security_group.id)
        return self.cicd_api.generate_jenkins_master_volume_and_mount_configuration(file_system, access_point,
                                                                                    self.MCP_CONFIGURATIONS_DIR_PATH)

    def update_ecs_mcp(self, private_dns_prefix, branch_name=None):
        """
        Build the MCP server image and deploy it.

        :param private_dns_prefix:
        :param branch_name:
        :return: ECS service.
        """

        dns_address = self.generate_mcp_dns_address(private_dns_prefix)

        build_number = self.mcp_ecs_api.get_next_build_number()
        image = self.mcp_ecs_api.build_api.run_build_and_upload_image_routine(branch_name, build_number)
        for image_registry_reference in image.tags:
            if self.mcp_ecs_api.configuration.ecr_repository_name in image_registry_reference:
                break
        else:
            raise ValueError(f"Was not able to find image with repo {self.mcp_ecs_api.configuration.ecr_repository_name}")

        task_definition = self.mcp_ecs_api.generate_ecs_task_definition(image_registry_reference,
                                                                        slug=self.configuration.mcp_service_name,
                                                                        requires_compatibilities=["FARGATE"])

        self.generate_mcp_efs_component_names()
        file_system = self.cicd_api.get_efs_file_system(self.configuration.mcp_efs_file_system_name)
        access_point = self.cicd_api.get_efs_access_point(file_system.id, self.configuration.mcp_efs_access_point_name)
        volumes, mount_points = self.cicd_api.generate_jenkins_master_volume_and_mount_configuration(
            file_system, access_point, self.MCP_CONFIGURATIONS_DIR_PATH)
        task_definition.set_storage(volumes=volumes, mount_points=mount_points)

        task_role = self.cicd_api.iam_api.get_role(self.get_mcp_task_role_name())
        exec_role = self.cicd_api.iam_api.get_role(self.get_mcp_task_execution_role_name())
        task_definition.set_roles(task_role=task_role.arn, execution_role=exec_role.arn)
        task_definition.set_ports(container_port=self.MCP_CONTAINER_PORT, host_port=self.MCP_CONTAINER_PORT)
        task_definition.set_environment_variables(self.generate_mcp_environment_variables(dns_address))
        self.set_mcp_container_secrets(task_definition)

        self.mcp_ecs_api.provision_ecs_task_definition_ng(task_definition)
        target_group = self.cicd_api.loadbalancer_api.get_targetgroup(
            self.mcp_ecs_api.configuration.service_private_target_group_name)
        return self.mcp_ecs_api.provision_ecs_service(task_definition, target_groups=[target_group])

    def set_mcp_container_secrets(self, task_definition):
        """
        Set the container secrets (generate_mcp_container_secrets) on the task definition, if any.

        :param task_definition:
        :return:
        """

        secrets = self.generate_mcp_container_secrets()
        if secrets:
            task_definition.container_definitions[0]["secrets"] = secrets

    def generate_mcp_public_url(self, dns_address):
        """
        The URL the MCP clients and the browser reach the server by: mcp_public_url, or https://<dns address>.

        :param dns_address:
        :return: e.g. "https://mcp.horey.com:1443", without a trailing "/".
        """

        public_url = (self.configuration.mcp_public_url or f"https://{dns_address}").rstrip("/")
        parts = urlsplit(public_url)
        try:
            # Only scheme, host and port: no path, query, fragment nor user info.
            valid = public_url == f"https://{parts.netloc}" and bool(parts.hostname) and parts.port != 0
            valid = valid and parts.username is None and parts.password is None
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"mcp_public_url must be https://<host>[:<port>] without a path, query or fragment, "
                             f"e.g. https://mcp.horey.com:1443, received: {public_url!r}")
        return public_url

    @staticmethod
    def is_allowed_host_covered(allowed_hosts, host):
        """
        The MCP server accepts the Host header: an exact entry, or a "<host>:*" entry for a host with a port
        (the MCP SDK DNS rebinding protection rules).

        :param allowed_hosts:
        :param host: e.g. "mcp.horey.com" or "mcp.horey.com:1443"
        :return:
        """

        return host in allowed_hosts or any(allowed.endswith(":*") and host.startswith(f"{allowed[:-2]}:")
                                            for allowed in allowed_hosts)

    def generate_mcp_allowed_hosts(self, dns_address, public_url):
        """
        Host header values the MCP server accepts: the DNS address, localhost, and the public URL host and host:port
        when not already covered.

        :param dns_address:
        :param public_url:
        :return:
        """

        allowed_hosts = [dns_address, f"{dns_address}:*", "127.0.0.1:*", "localhost:*"]
        parts = urlsplit(public_url)
        hosts = [parts.hostname] + ([f"{parts.hostname}:{parts.port}"] if parts.port else [])
        for host in hosts:
            if not self.is_allowed_host_covered(allowed_hosts, host):
                allowed_hosts.append(host)
        return allowed_hosts

    def generate_mcp_environment_variables(self, dns_address):
        """
        MCP server configuration, HOREY_MCP_* environment variables. The OAuth client secrets are container secrets
        (generate_mcp_container_secrets), not environment variables.

        :param dns_address: the server is reached by: accepted as Host header besides localhost and the public URL.
        :return:
        """

        public_url = self.generate_mcp_public_url(dns_address)
        env_vars = {
            "HOREY_MCP_HOST": "0.0.0.0",
            "HOREY_MCP_PORT": str(self.MCP_CONTAINER_PORT),
            "HOREY_MCP_STREAMABLE_HTTP_PATH": self.MCP_STREAMABLE_HTTP_PATH,
            "HOREY_MCP_CONFIGURATIONS_DIR_PATH": self.MCP_CONFIGURATIONS_DIR_PATH,
            "HOREY_MCP_ALLOWED_HOSTS": ",".join(self.generate_mcp_allowed_hosts(dns_address, public_url)),
        }
        if self.configuration.mcp_google_oauth_client_id and self.configuration.mcp_okta_client_id:
            raise ValueError("configure either Google or Okta OAuth for the MCP server, not both")

        if self.configuration.mcp_google_oauth_client_id:
            if not self.configuration.mcp_google_oauth_client_secret_name:
                raise ValueError("mcp_google_oauth_client_secret_name must be set with mcp_google_oauth_client_id")
            env_vars.update({
                "HOREY_MCP_PUBLIC_URL": public_url,
                "HOREY_MCP_GOOGLE_OAUTH_CLIENT_ID": self.configuration.mcp_google_oauth_client_id,
                "HOREY_MCP_GOOGLE_OAUTH_ALLOWED_EMAILS": ",".join(self.configuration.mcp_google_oauth_allowed_emails or []),
                "HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS": ",".join(self.configuration.mcp_google_oauth_allowed_domains or []),
            })
        elif self.configuration.mcp_okta_client_id:
            env_vars.update(self.generate_mcp_okta_environment_variables(public_url))
        else:
            logger.warning("MCP server without authentication: anything reaching it can call every tool")
        return [{"name": name, "value": value} for name, value in env_vars.items()]

    def generate_mcp_okta_environment_variables(self, public_url):
        """
        The Okta OAuth environment variables. The client secret is a container secret.

        :param public_url:
        :return:
        """

        issuer = self.configuration.mcp_okta_issuer
        if not issuer or urlsplit(issuer).scheme != "https" or not urlsplit(issuer).hostname:
            raise ValueError("mcp_okta_issuer must be set with mcp_okta_client_id: an https URL, e.g. "
                             "https://org-horey.okta.com")
        if not self.configuration.mcp_okta_client_secret_name:
            raise ValueError("mcp_okta_client_secret_name must be set with mcp_okta_client_id")
        if not self.configuration.mcp_okta_allowed_groups:
            raise ValueError("mcp_okta_allowed_groups must be set with mcp_okta_client_id: otherwise any Okta user "
                             "of the org can call every tool")

        env_vars = {
            "HOREY_MCP_AUTH_PROVIDER": "okta",
            "HOREY_MCP_PUBLIC_URL": public_url,
            "HOREY_MCP_OKTA_ISSUER": issuer.rstrip("/"),
            "HOREY_MCP_OKTA_CLIENT_ID": self.configuration.mcp_okta_client_id,
            "HOREY_MCP_OKTA_ALLOWED_GROUPS": ",".join(self.configuration.mcp_okta_allowed_groups),
        }
        if self.configuration.mcp_okta_required_amr:
            env_vars["HOREY_MCP_OKTA_REQUIRED_AMR"] = ",".join(self.configuration.mcp_okta_required_amr)
        return env_vars

    def generate_mcp_container_secrets(self):
        """
        Container secrets injected by ECS from Secrets Manager: the Google and / or Okta OAuth client secret.

        :return: [] without OAuth.
        """

        secrets = []
        if self.configuration.mcp_google_oauth_client_secret_name:
            secrets.append({"name": "HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET",
                            "valueFrom": self.generate_mcp_google_oauth_client_secret_arn()})
        if self.configuration.mcp_okta_client_secret_name:
            secrets.append({"name": "HOREY_MCP_OKTA_CLIENT_SECRET",
                            "valueFrom": self.generate_mcp_secret_arn(self.configuration.mcp_okta_client_secret_name)})
        return secrets

    def generate_mcp_secret_arn(self, secret_name):
        """
        Partial ARN (no random suffix) of a Secrets Manager secret in the environment region, accepted by ECS as
        valueFrom.

        :param secret_name:
        :return:
        """

        return f"arn:aws:secretsmanager:{self.environment_api.configuration.region}:" \
               f"{self.environment_api.aws_api.ecs_client.account_id}:secret:{secret_name}"

    def generate_mcp_google_oauth_client_secret_arn(self):
        """
        Partial ARN (no random suffix) of the Google OAuth client secret, accepted by ECS as valueFrom.

        :return:
        """

        return self.generate_mcp_secret_arn(self.configuration.mcp_google_oauth_client_secret_name)

    def generate_mcp_task_execution_role_inline_policies(self):
        """
        Reading the container secrets, if any.

        :return:
        """

        secret_arns = [secret["valueFrom"] for secret in self.generate_mcp_container_secrets()]
        if not secret_arns:
            return []
        policy = IamPolicy({})
        policy.name = "inline_secrets"
        policy.document = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["secretsmanager:GetSecretValue"],
                    # Secrets Manager appends a random suffix to the secret ARN.
                    "Resource": [f"{secret_arn}-*" for secret_arn in secret_arns]
                }
            ]
        }
        return [policy]

    @staticmethod
    def add_mcp_packages_to_mcp_pyproject(build_horey_dir_path, source_code_directory_path, package_names):
        """
        Add horey.<package_name>>=<source version> to the [project].dependencies of the copied
        horey.mcp pyproject.toml. Dependencies already there are kept as is.

        :param build_horey_dir_path: horey sources copied to the build directory.
        :param source_code_directory_path: horey repository, the packages' versions source.
        :param package_names: e.g. ["jenkins_api", "github_api"]
        :return:
        """

        pyproject_path = Path(build_horey_dir_path) / "mcp" / "pyproject.toml"
        dependencies = StandaloneMethods.load_pyproject(pyproject_path).get("project", {}).get("dependencies", [])
        existing_names = {re.split(r"[<>=!~;\[ ]", dependency, maxsplit=1)[0].strip()
                          for dependency in dependencies}

        new_dependencies = []
        for package_name in package_names:
            if f"horey.{package_name}" in existing_names:
                continue
            package_pyproject_path = Path(source_code_directory_path) / package_name / "pyproject.toml"
            version = StandaloneMethods.load_pyproject(package_pyproject_path).get("project", {}).get("version")
            if not version:
                raise ValueError(f"Can not find [project].version in {package_pyproject_path}")
            new_dependencies.append(f"horey.{package_name}>={version}")

        if not new_dependencies:
            return

        lines = pyproject_path.read_text(encoding="utf-8").splitlines(keepends=True)
        for index, line in enumerate(lines):
            if re.match(r"^dependencies\s*=\s*\[", line):
                break
        else:
            raise ValueError(f"Can not find [project].dependencies in {pyproject_path}")

        lines[index + 1:index + 1] = [f'    "{dependency}",\n' for dependency in new_dependencies]
        pyproject_path.write_text("".join(lines), encoding="utf-8")

    def prepare_mcp_image_build_directory(self, source_code_directory_path, build_number):
        """
        Dockerfile installing horey.mcp, the mcp_packages and the plugins of mcp_plugin_scripts_dir_path,
        with the horey sources they need.
        The mcp_packages are added to the copied horey.mcp pyproject.toml dependencies, so a single
        horey.mcp installation installs them with the recursive horey dependencies resolution.

        :param source_code_directory_path: horey repository.
        :param build_number:
        :return: build directory.
        """

        source_code_directory_path = Path(source_code_directory_path)
        build_api = self.mcp_build_api
        build_dir_path = build_api.docker_build_directory
        build_dir_path.mkdir(parents=True, exist_ok=True)
        dockerfile_path = build_dir_path / "Dockerfile"
        dockerfile_path.write_text(f"FROM {self.MCP_BASE_IMAGE}\n")
        build_api.add_horey_base_to_dockerfile(dockerfile_path)

        mcp_packages = [package_name for package_name in self.configuration.mcp_packages if package_name != "mcp"]
        for package_name in ["mcp"] + mcp_packages:
            StandaloneMethods.copy_horey_package_required_packages_to_build_dir(package_name, build_dir_path,
                                                                                source_code_directory_path)
        self.add_mcp_packages_to_mcp_pyproject(build_dir_path / "horey", source_code_directory_path, mcp_packages)

        build_api.add_docker_instruction_copy(dockerfile_path, "horey", before_comment="HOREY_REPOS_END")
        build_api.add_docker_instruction_run(
            dockerfile_path,
            "python /horey/h_packager/horey/h_packager/h_packager.py install horey.mcp "
            "--pip_api_configuration /horey/pip_api_docker_configuration.py",
            before_comment="HOREY_REPOS_END")

        lines = []
        if self.configuration.mcp_plugin_scripts_dir_path:
            shutil.copytree(self.configuration.mcp_plugin_scripts_dir_path,
                            build_dir_path / self.MCP_PLUGIN_SCRIPTS_DIR_NAME)
            plugin_scripts_image_path = f"/opt/horey/mcp/{self.MCP_PLUGIN_SCRIPTS_DIR_NAME}"
            lines += [
                "# External MCP plugins, installed by the plugin scripts.\n",
                "RUN pip3 install --break-system-packages uv\n",
                f"COPY {self.MCP_PLUGIN_SCRIPTS_DIR_NAME} {plugin_scripts_image_path}\n",
                f'RUN export HOREY_MCP_PYTHON="$(command -v python)" \\\n'
                f'    && for script_path in {plugin_scripts_image_path}/*.sh; do \\\n'
                f'        [ -e "${{script_path}}" ] || continue; \\\n'
                f'        echo "Running MCP plugin script ${{script_path}}"; \\\n'
                f'        bash -euo pipefail "${{script_path}}" || '
                f'{{ echo "ERROR: MCP plugin script ${{script_path}} failed"; exit 1; }}; \\\n'
                f'    done\n',
            ]

        lines += [
            f"ENV HOREY_MCP_CONFIGURATIONS_DIR_PATH={self.MCP_CONFIGURATIONS_DIR_PATH}\n",
            "ENV HOREY_MCP_HOST=0.0.0.0\n",
            f"ENV HOREY_MCP_PORT={self.MCP_CONTAINER_PORT}\n",
            "# Not / : the horey sources have an \"mcp\" directory, it must not shadow the mcp SDK.\n",
            "WORKDIR /opt/horey/mcp\n",
            f"EXPOSE {self.MCP_CONTAINER_PORT}\n",
        ]
        with open(dockerfile_path, "a", encoding="utf-8") as file_handler:
            file_handler.writelines(["\n"] + lines)
        build_api.add_docker_instruction_entrypoint(dockerfile_path, '["python", "-m", "horey.mcp.mcp_server"]')

        build_api.add_build_metadata_file(build_dir_path, build_number)
        return build_dir_path
