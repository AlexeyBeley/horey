"""
MCP tools of horey.infrastructure_api EC2API: EC2 instances, security groups and flow logs of the environment VPC,
managed prefix lists of the environment region. The tools changing them are not read-only.
"""

import datetime
from typing import Any

from horey.infrastructure_api.ec2_api import EC2API
from horey.infrastructure_api.ec2_api_configuration_policy import EC2APIConfigurationPolicy
from horey.infrastructure_api.infrastructure_api import InfrastructureAPI
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.mcp_tools.cloudwatch_api_mcp_tools import parse_time


def ec2_instance_summary(ec2_instance: Any) -> dict[str, Any]:
    """
    The fields of an EC2Instance needed to work with it.
    """

    placement = getattr(ec2_instance, "placement", None) or {}
    launch_time = getattr(ec2_instance, "launch_time", None)
    return {"id": getattr(ec2_instance, "id", None), "name": ec2_instance.get_tagname(ignore_missing_tag=True),
            "state": (getattr(ec2_instance, "state", None) or {}).get("Name"),
            "instance_type": ec2_instance.instance_type, "private_ip_address": ec2_instance.private_ip_address,
            "public_ip_address": ec2_instance.public_ip_address, "private_dns_name": ec2_instance.private_dns_name,
            "subnet_id": ec2_instance.subnet_id, "availability_zone": placement.get("AvailabilityZone"),
            "image_id": ec2_instance.image_id, "key_name": ec2_instance.key_name,
            "security_groups": [{"id": group.get("GroupId"), "name": group.get("GroupName")}
                                for group in ec2_instance.security_groups or []],
            "launch_time": launch_time.isoformat() if isinstance(launch_time, datetime.datetime) else launch_time}


def ip_permission_summary(permission: dict[str, Any]) -> dict[str, Any]:
    """
    A security group rule: protocol, ports and the sources (CIDRs, prefix lists, security groups) with descriptions.
    """

    return {"protocol": "all" if permission.get("IpProtocol") == "-1" else permission.get("IpProtocol"),
            "from_port": permission.get("FromPort"), "to_port": permission.get("ToPort"),
            "cidrs": [{"cidr": ip_range.get("CidrIp"), "description": ip_range.get("Description")}
                      for ip_range in permission.get("IpRanges", [])]
                     + [{"cidr": ip_range.get("CidrIpv6"), "description": ip_range.get("Description")}
                        for ip_range in permission.get("Ipv6Ranges", [])],
            "prefix_lists": [prefix_list.get("PrefixListId") for prefix_list in permission.get("PrefixListIds", [])],
            "security_groups": [{"id": pair.get("GroupId"), "description": pair.get("Description")}
                                for pair in permission.get("UserIdGroupPairs", [])]}


def security_group_summary(security_group: Any) -> dict[str, Any]:
    """
    The fields of an EC2SecurityGroup: id, name, description, VPC and the rules.
    """

    return {"id": getattr(security_group, "id", None), "name": security_group.name,
            "description": security_group.description, "vpc_id": security_group.vpc_id,
            "ingress": [ip_permission_summary(permission) for permission in security_group.ip_permissions or []],
            "egress": [ip_permission_summary(permission)
                       for permission in security_group.ip_permissions_egress or []]}


def flow_log_summary(flow_log: Any) -> dict[str, Any]:
    """
    The fields of a VPCFlowLog: what it captures, where it delivers and the delivery status.
    """

    creation_time = getattr(flow_log, "creation_time", None)
    return {"id": getattr(flow_log, "id", None), "name": flow_log.name, "resource_id": flow_log.resource_id,
            "traffic_type": flow_log.traffic_type, "log_destination_type": flow_log.log_destination_type,
            "log_destination": flow_log.log_destination, "log_group_name": flow_log.log_group_name,
            "deliver_logs_permission_arn": flow_log.deliver_logs_permission_arn,
            "flow_log_status": flow_log.flow_log_status, "deliver_logs_status": flow_log.deliver_logs_status,
            "deliver_logs_error_message": getattr(flow_log, "deliver_logs_error_message", None),
            "log_format": flow_log.log_format, "max_aggregation_interval": flow_log.max_aggregation_interval,
            "creation_time": creation_time.isoformat() if isinstance(creation_time, datetime.datetime)
            else creation_time}


def prefix_list_summary(prefix_list: Any, include_entries: bool = True) -> dict[str, Any]:
    """
    The fields of a ManagedPrefixList; with include_entries also its CIDRs and the resources referencing it.
    """

    ret = {"id": getattr(prefix_list, "id", None), "name": prefix_list.name, "arn": getattr(prefix_list, "arn", None),
           "owner_id": prefix_list.owner_id, "aws_managed": prefix_list.aws_managed,
           "address_family": prefix_list.address_family, "max_entries": prefix_list.max_entries,
           "version": prefix_list.version, "state": prefix_list.state,
           "state_message": getattr(prefix_list, "state_message", None)}
    if include_entries:
        ret["entries"] = [{"cidr": entry.cidr, "description": entry.description} for entry in prefix_list.entries]
        ret["associations"] = [{"resource_id": association.resource_id,
                                "resource_owner": getattr(association, "resource_owner", None)}
                               for association in prefix_list.associations]
    return ret


class EC2APIMCPTools(BaseMCPTools):
    """
    EC2API tools.
    """

    def ec2_api(self, configuration_name: str | None) -> EC2API:
        """
        EC2API of the configuration environment.
        """

        return InfrastructureAPI.get_ec2_api(EC2APIConfigurationPolicy(), self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def ec2_list_instances(name: str = "", tags: dict[str, list[str]] | None = None, states: list[str] | None = None,
                               configuration_name: str | None = None) -> list[dict[str, Any]]:
            """
            List the EC2 instances of the environment VPC (needs vpc_name in the configuration): id, name, state, type,
            IPs, subnet, availability zone, image, key, security groups, launch time.
            name: Name tag value, "*" wildcards allowed, e.g. "*-runner". tags: {"tag name": ["values"]}.
            states: e.g. ["running", "stopped"]; terminated instances are listed by AWS for about an hour.
            """
            tags_dict = dict(tags or {})
            if name:
                tags_dict["Name"] = [name]
            instances = [ec2_instance_summary(instance)
                         for instance in self.ec2_api(configuration_name).get_instances(tags_dict=tags_dict)]
            return [instance for instance in instances if not states or instance["state"] in states]

        @self.registry.tool(read_only=True)
        def ec2_get_instance(name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """Get the EC2 instance of the environment VPC by its Name tag. Fails unless exactly one matches."""
            return ec2_instance_summary(self.ec2_api(configuration_name).get_instance(name=name))

        @self.registry.tool(read_only=True)
        def ec2_get_security_group(name: str = "", group_id: str = "",
                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a security group of the environment VPC by name or id: description and the ingress and egress rules
            (protocol, ports, source CIDRs, prefix lists and security groups with descriptions).
            """
            if bool(name) == bool(group_id):
                raise ValueError("Pass name or group_id")
            return security_group_summary(self.ec2_api(configuration_name).get_security_group(name=name or None,
                                                                                         group_id=group_id or None))

        @self.registry.tool(read_only=True)
        def ec2_get_ubuntu_24_04_image(architecture: str = "amd64",
                                       configuration_name: str | None = None) -> dict[str, Any]:
            """Get the latest Canonical Ubuntu 24.04 AMI of the environment region. architecture: amd64 or arm64."""
            ami = self.ec2_api(configuration_name).get_ubuntu24_04_image(architecture=architecture)
            return {"id": ami.id, "name": getattr(ami, "name", None),
                    "creation_date": self.registry.to_jsonable(getattr(ami, "creation_date", None)),
                    "architecture": architecture}

        @self.registry.tool(read_only=True)
        def ec2_get_private_subnets_offering_instance_type(instance_type: str,
                                                           configuration_name: str | None = None) -> list[dict[str, Any]]:
            """List the environment private subnets whose availability zone offers an instance type, e.g. "t3a.small"."""
            api = self.ec2_api(configuration_name)
            subnets = api.choose_subnets_with_instance_type_offerings(instance_type, api.environment_api.private_subnets)
            return [{"id": subnet.id, "availability_zone": subnet.availability_zone, "cidr_block": subnet.cidr_block}
                    for subnet in subnets]

        @self.registry.tool(idempotent=True)
        def ec2_start_instance(name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """Start the EC2 instance with this Name tag and wait until it runs (about a minute). Running - no change."""
            return ec2_instance_summary(self.ec2_api(configuration_name).start_instance(name=name))

        @self.registry.tool(destructive=True, idempotent=True)
        def ec2_stop_instance(name: str, wait: bool = False, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Stop (force) the EC2 instance with this Name tag. Returns right away unless wait: check the state with
            ec2_get_instance. Instance store data is lost.
            """
            return ec2_instance_summary(self.ec2_api(configuration_name).stop_instance(name=name, asynchronous=not wait))

        @self.registry.tool(destructive=True)
        def ec2_dispose_instance(name: str, missing_ok: bool = True, configuration_name: str | None = None) -> str:
            """
            Terminate the EC2 instance with this Name tag. Irreversible: the instance and its delete-on-termination
            volumes are deleted. missing_ok: no instance - success.
            """
            self.ec2_api(configuration_name).dispose_instance(name=name, missing_ok=missing_ok)
            return f"Instance {name} terminated (or did not exist)"

        @self.registry.tool(idempotent=True)
        def ec2_provision_security_group(name: str, description: str = "",
                                         configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create a security group in the environment VPC, tagged with the environment tags, if it does not exist.
            Its rules are not changed: add them with ec2_security_group_add_rule.
            """
            api = self.ec2_api(configuration_name)
            api.provision_security_group(name=name, description=description or None)
            return security_group_summary(api.get_security_group(name=name))

        @self.registry.tool(idempotent=True)
        def ec2_provision_alb_security_group(public: bool = False,
                                             configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create the environment internal (private) or external (public) ALB security group if it does not exist.
            Needs environment_level and environment_name in the configuration.
            """
            api = self.ec2_api(configuration_name)
            security_group = api.provision_public_alb_security_group() if public else \
                api.provision_private_alb_security_group()
            return security_group_summary(api.get_security_group(name=security_group.name))

        @self.registry.tool(idempotent=True)
        def ec2_security_group_add_rule(security_group_name: str, source_security_group_id: str, from_port: int,
                                        to_port: int | None = None,
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            Allow TCP from_port..to_port (default: from_port) into a security group of the environment VPC from another
            security group (source_security_group_id, e.g. "sg-0123"). Existing rule - no change.
            Returns the updated group.
            """
            api = self.ec2_api(configuration_name)
            api.security_group_add_rule(api.get_security_group(name=security_group_name),
                                        source_group=source_security_group_id,
                                        port_range=[from_port, from_port if to_port is None else to_port])
            return security_group_summary(api.get_security_group(name=security_group_name))

        @self.registry.tool(idempotent=True)
        def ec2_provision_ssh_key(name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create an ed25519 EC2 key pair if it does not exist. The private key is saved to Secrets Manager
            in the environment region, as a secret named like the key: download it with download_secret_file.
            """
            key_pair = self.ec2_api(configuration_name).provision_ssh_key(name)
            return {"name": key_pair.name, "id": getattr(key_pair, "id", None), "key_type": key_pair.key_type,
                    "private_key_secret_name": key_pair.name}

        @self.registry.tool()
        def ec2_provision_ubuntu_24_04_instance(name: str, security_group_names: list[str], instance_type: str = "",
                                                architecture: str = "amd64", volume_size: int = 30, key_name: str = "",
                                                wait: bool = False,
                                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create an Ubuntu 24.04 EC2 instance in an environment private subnet (no public IP), tagged Name=name,
            unless a running or pending instance with this name exists. Costs money while it runs.
            security_group_names: of the environment VPC. instance_type: default t3a.medium (amd64), t4g.medium (arm64).
            key_name: default - a new key "key_<name>", its private key saved to Secrets Manager.
            volume_size: root gp3 volume GB. wait: until the instance runs (minutes), else return right away.
            """
            api = self.ec2_api(configuration_name)
            security_groups = [api.get_security_group(name=group_name) for group_name in security_group_names]
            ec2_instance = api.provision_ubuntu_24_04_instance(name, security_groups=security_groups,
                                                               volume_size=volume_size, key_name=key_name or None,
                                                               instance_type=instance_type or None,
                                                               architecture=architecture, asynchronous=not wait)
            return ec2_instance_summary(ec2_instance)

        @self.registry.tool(read_only=True)
        def ec2_list_flow_logs(resource_ids: list[str] | None = None,
                               configuration_name: str | None = None) -> list[dict[str, Any]]:
            """
            List the VPC flow logs of the environment VPC resources: id, name, captured resource and traffic type,
            destination, delivery status and errors, record format.
            resource_ids: VPC, subnet or network interface ids of the environment VPC. Default: the VPC and its subnets.
            Read cloud-watch-logs destination records with filter_log_events / run_insights_query on log_group_name.
            """
            return [flow_log_summary(flow_log)
                    for flow_log in self.ec2_api(configuration_name).get_flow_logs(resource_ids=resource_ids or None)]

        @self.registry.tool(read_only=True)
        def ec2_get_flow_log(flow_log_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """Get a VPC flow log of the environment VPC resources by id ("fl-..."), see ec2_list_flow_logs."""
            return flow_log_summary(self.ec2_api(configuration_name).get_flow_log(flow_log_id))

        @self.registry.tool(idempotent=True)
        def ec2_provision_flow_log(log_destination: str, resource_id: str = "",
                                   log_destination_type: str = "cloud-watch-logs", traffic_type: str = "ALL",
                                   deliver_logs_permission_arn: str = "", log_format: str = "",
                                   max_aggregation_interval: int = 600, name: str = "",
                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create a VPC flow log, tagged with the environment tags, unless one with the same resource, traffic type
            and destination exists. Delivered logs cost money (ingestion and storage).
            log_destination: cloud-watch-logs - log group name or ARN; s3 - bucket ARN, optionally with a folder,
            e.g. "arn:aws:s3:::bucket-horey/flow-logs/"; kinesis-data-firehose - delivery stream ARN.
            resource_id: the environment VPC (default), its subnet ("subnet-...") or network interface ("eni-...").
            log_destination_type: cloud-watch-logs | s3 | kinesis-data-firehose. traffic_type: ALL | ACCEPT | REJECT.
            deliver_logs_permission_arn: IAM role ARN allowed to publish to the log group, required for
            cloud-watch-logs. log_format: custom record fields, e.g. "${srcaddr} ${dstaddr} ${dstport} ${action}",
            default - the AWS default format. max_aggregation_interval: seconds, 60 or 600.
            name: Name tag, default flow-log-<resource_id>-<traffic_type>.
            """
            flow_log = self.ec2_api(configuration_name).provision_flow_log(
                log_destination, resource_id=resource_id or None, log_destination_type=log_destination_type,
                traffic_type=traffic_type, deliver_logs_permission_arn=deliver_logs_permission_arn or None,
                log_format=log_format or None, max_aggregation_interval=max_aggregation_interval, name=name or None)
            return flow_log_summary(flow_log)

        @self.registry.tool(destructive=True, idempotent=True)
        def ec2_dispose_flow_log(flow_log_id: str, missing_ok: bool = True,
                                 configuration_name: str | None = None) -> str:
            """
            Delete a VPC flow log of the environment VPC resources by id ("fl-..."): the traffic stops being captured.
            The already delivered logs are kept. missing_ok: no flow log - success.
            """
            if self.ec2_api(configuration_name).dispose_flow_log(flow_log_id, missing_ok=missing_ok):
                return f"Flow log {flow_log_id} deleted"
            return f"Flow log {flow_log_id} did not exist"

        @self.registry.tool()
        def ec2_get_flow_logs_integration_template(flow_log_id: str, config_delivery_s3_destination_arn: str,
                                                   integration_result_s3_destination_arn: str,
                                                   partition_load_frequency: str = "none",
                                                   partition_start_date: str = "", partition_end_date: str = "",
                                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Generate a CloudFormation template integrating an s3 destination flow log with Amazon Athena
            (database, table, partitions and named queries). The template is written to
            config_delivery_s3_destination_arn (an S3 folder ARN); nothing is deployed. Returns its URL.
            integration_result_s3_destination_arn: S3 folder ARN for the Athena query results.
            partition_load_frequency: none | daily | weekly | monthly.
            partition_start_date, partition_end_date: ISO 8601 or a duration before now ("30d"), with a frequency.
            """
            url = self.ec2_api(configuration_name).get_flow_logs_integration_template(
                flow_log_id, config_delivery_s3_destination_arn, integration_result_s3_destination_arn,
                partition_load_frequency=partition_load_frequency,
                partition_start_date=parse_time(partition_start_date) if partition_start_date else None,
                partition_end_date=parse_time(partition_end_date) if partition_end_date else None)
            return {"flow_log_id": flow_log_id, "template_url": url}

        @self.registry.tool(read_only=True)
        def ec2_list_prefix_lists(name: str = "", include_aws_managed: bool = True, include_entries: bool = False,
                                  configuration_name: str | None = None) -> list[dict[str, Any]]:
            """
            List the managed prefix lists of the environment region: id, name, owner, address family, max entries,
            version, state. name: "*" wildcards allowed. include_aws_managed: also AWS-managed lists
            (e.g. com.amazonaws.<region>.s3), usable in security group rules but not changeable.
            include_entries: also the CIDRs and the referencing security groups/route tables (slower).
            Security group rules show prefix lists by id, see ec2_get_security_group.
            """
            prefix_lists = self.ec2_api(configuration_name).get_prefix_lists(
                name=name or None, include_aws_managed=include_aws_managed, full_information=include_entries)
            return [prefix_list_summary(prefix_list, include_entries=include_entries) for prefix_list in prefix_lists]

        @self.registry.tool(read_only=True)
        def ec2_get_prefix_list(name: str = "", prefix_list_id: str = "",
                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get a managed prefix list of the environment region by exact name or id ("pl-..."): its CIDR entries
            with descriptions and the security groups/route tables referencing it.
            """
            return prefix_list_summary(self.ec2_api(configuration_name).get_prefix_list(
                name=name or None, prefix_list_id=prefix_list_id or None))

        @self.registry.tool(destructive=True, idempotent=True)
        def ec2_provision_prefix_list(name: str, entries: list[dict[str, str]], max_entries: int = 0,
                                      address_family: str = "IPv4", declarative: bool = False,
                                      configuration_name: str | None = None) -> dict[str, Any]:
            """
            Create a customer managed prefix list in the environment region, tagged with the environment tags,
            or update the entries of the existing one with this name. Waits for the change to complete.
            entries: [{"cidr": "10.0.0.0/16", "description": "office-horey"}], description optional.
            declarative: also remove the existing CIDRs not in entries (destructive: security group rules and routes
            referencing the list change at once). Default - only add CIDRs and update descriptions.
            max_entries: each security group rule referencing the list counts as max_entries rules against the quota.
            0 - new list: max(len(entries), 10); existing: kept, grown if the entries do not fit. Never shrunk.
            address_family: IPv4 | IPv6. AWS-managed lists can not be changed.
            """
            prefix_list = self.ec2_api(configuration_name).provision_prefix_list(
                name, entries, max_entries=max_entries or None, address_family=address_family,
                declarative=declarative)
            return prefix_list_summary(prefix_list)

        @self.registry.tool(destructive=True, idempotent=True)
        def ec2_dispose_prefix_list(name: str = "", prefix_list_id: str = "", missing_ok: bool = True,
                                    configuration_name: str | None = None) -> str:
            """
            Delete a customer managed prefix list of the environment region by exact name or id ("pl-...").
            Refused while security groups or route tables reference it (see ec2_get_prefix_list associations).
            missing_ok: no prefix list - success.
            """
            if self.ec2_api(configuration_name).dispose_prefix_list(name=name or None,
                                                                    prefix_list_id=prefix_list_id or None,
                                                                    missing_ok=missing_ok):
                return f"Prefix list {name or prefix_list_id} deleted"
            return f"Prefix list {name or prefix_list_id} did not exist"
