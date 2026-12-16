"""
MCP tools of horey.infrastructure_api VPCInspectionAPI: read-only EC2 networking (security groups, network
interfaces, subnets, route tables, network ACLs, VPCs, NAT gateways, VPC endpoints, Reachability Analyzer results)
and instance diagnostics (status checks, scrubbed console output, volumes, snapshots) of the environment region.
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, tags_dict, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.mcp_tools.ec2_api_mcp_tools import ip_permission_summary
from horey.infrastructure_api.vpc_inspection_api import VPCInspectionAPI


def security_group_details(group: dict[str, Any]) -> dict[str, Any]:
    """
    Security group with its rules and the number of network interfaces using it.
    """

    return {"id": group.get("GroupId"), "name": group.get("GroupName"), "description": group.get("Description"),
            "vpc_id": group.get("VpcId"), "tags": tags_dict(group.get("Tags")),
            "network_interface_count": group.get("NetworkInterfaceCount"),
            "ingress": [ip_permission_summary(permission) for permission in group.get("IpPermissions", [])],
            "egress": [ip_permission_summary(permission) for permission in group.get("IpPermissionsEgress", [])]}


def network_interface_summary(interface: dict[str, Any]) -> dict[str, Any]:
    """
    ENI: IPs, owner (instance, or service via description / requester), groups, subnet.
    """

    attachment = interface.get("Attachment") or {}
    return {"id": interface.get("NetworkInterfaceId"), "status": interface.get("Status"),
            "interface_type": interface.get("InterfaceType"), "description": interface.get("Description"),
            "requester_id": interface.get("RequesterId"), "requester_managed": interface.get("RequesterManaged"),
            "private_ip_addresses": [address.get("PrivateIpAddress")
                                     for address in interface.get("PrivateIpAddresses", [])],
            "public_ip": (interface.get("Association") or {}).get("PublicIp"),
            "ipv6_addresses": [address.get("Ipv6Address") for address in interface.get("Ipv6Addresses", [])],
            "attachment": {"instance_id": attachment.get("InstanceId"),
                           "instance_owner_id": attachment.get("InstanceOwnerId"),
                           "status": attachment.get("Status")} if attachment else None,
            "security_groups": [{"id": group.get("GroupId"), "name": group.get("GroupName")}
                                for group in interface.get("Groups", [])],
            "subnet_id": interface.get("SubnetId"), "vpc_id": interface.get("VpcId"),
            "availability_zone": interface.get("AvailabilityZone"), "tags": tags_dict(interface.get("TagSet"))}


def generic_summary(item: dict[str, Any]) -> dict[str, Any]:
    """
    Any EC2 resource: snake_case, tags as a dict, Name tag as name.
    """

    tags = tags_dict(item.get("Tags"))
    ret = to_snake({key: value for key, value in item.items() if key != "Tags"})
    ret["name"] = tags.get("Name")
    ret["tags"] = tags
    return ret


class VPCInspectionAPIMCPTools(BaseMCPTools):
    """
    VPCInspectionAPI tools.
    """

    def vpc(self, configuration_name: str | None) -> VPCInspectionAPI:
        """
        VPCInspectionAPI of the configuration environment.
        """

        return VPCInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals, too-many-statements
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def ec2_list_security_groups(name_contains: str = "", vpc_id: str = "", tags: dict[str, list[str]] | None = None,
                                     limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the security groups of the environment region (any VPC): id, name, description, VPC, tags, inbound and
            outbound rules (protocol, ports, CIDRs, prefix lists, referenced security groups) and how many network
            interfaces use each. Use it for "why can't A reach B" and to find unused groups.
            name_contains: case-insensitive group name or Name tag substring. tags: {"tag name": ["values"]},
            "*" wildcards, [] - the tag exists. limit: 1-500; truncated: more exist.
            """
            groups, truncated = self.vpc(configuration_name).list_security_groups(
                name_contains=name_contains, vpc_id=vpc_id, tag_filters=tags, limit=limit)
            return page([security_group_details(group) for group in groups], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_network_interfaces(ip_address: str = "", subnet_id: str = "", description_contains: str = "",
                                        vpc_id: str = "", limit: int = 50,
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the network interfaces (ENIs) of the environment region: id, type, description, requester, private and
            public IPs, attachment (instance), security groups, subnet, AZ.
            Use it to map an IP seen in logs to its owner: the description tells a load balancer node
            ("ELB app/<name>/..."), an ECS task ("arn:aws:ecs:..." attachment), a Lambda, a NAT gateway, an endpoint.
            ip_address: private, public or IPv6 address. description_contains: case-insensitive substring.
            limit: 1-500; truncated: more exist.
            """
            interfaces, truncated = self.vpc(configuration_name).list_network_interfaces(
                ip_address=ip_address, subnet_id=subnet_id, description_contains=description_contains, vpc_id=vpc_id,
                limit=limit)
            return page([network_interface_summary(interface) for interface in interfaces], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_subnets(vpc_id: str = "", name_contains: str = "", tags: dict[str, list[str]] | None = None,
                             limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the subnets of the environment region: id, name, VPC, CIDR, AZ and AZ id, available IP count,
            public IP on launch, tags. Use it for IP exhaustion and to see which subnets are public or private
            (then ec2_list_route_tables). name_contains: Name tag substring. limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            subnets, truncated = api.list_resources("describe_subnets", "Subnets",
                                                    api.filters(tags, vpc_id=vpc_id), name_contains=name_contains,
                                                    limit=limit)
            return page([generic_summary(subnet) for subnet in subnets], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_route_tables(vpc_id: str = "", subnet_id: str = "", limit: int = 50,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the route tables of the environment region: id, name, VPC, associations (subnets, main, gateways) and
            routes (destination CIDR / prefix list, target: internet gateway, NAT gateway, transit gateway, peering,
            VPC endpoint, ENI; state - blackhole routes break connectivity).
            subnet_id: the table explicitly associated with the subnet (none - the VPC main table applies).
            limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            tables, truncated = api.list_resources("describe_route_tables", "RouteTables",
                                                   api.filters(vpc_id=vpc_id, association__subnet_id=subnet_id),
                                                   limit=limit)
            return page([generic_summary(table) for table in tables], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_network_acls(vpc_id: str = "", subnet_id: str = "", limit: int = 50,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the network ACLs of the environment region: id, VPC, default flag, associated subnets and the inbound /
            outbound entries by rule number (protocol, ports, CIDR, allow/deny). NACLs are stateless: return traffic on
            ephemeral ports needs its own rule. limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            acls, truncated = api.list_resources("describe_network_acls", "NetworkAcls",
                                                 api.filters(vpc_id=vpc_id, association__subnet_id=subnet_id),
                                                 limit=limit)
            for acl in acls:
                acl["Entries"] = sorted(acl.get("Entries", []), key=lambda entry: (entry.get("Egress"),
                                                                                   entry.get("RuleNumber")))
            return page([generic_summary(acl) for acl in acls], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_vpcs(tags: dict[str, list[str]] | None = None, name_contains: str = "", limit: int = 50,
                          configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the VPCs of the environment region: id, name, CIDR blocks (IPv4 and IPv6), default flag, state,
            DHCP options, tenancy, tags. limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            vpcs, truncated = api.list_resources("describe_vpcs", "Vpcs", api.filters(tags),
                                                 name_contains=name_contains, limit=limit)
            return page([generic_summary(vpc) for vpc in vpcs], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_nat_gateways(vpc_id: str = "", limit: int = 50,
                                  configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the NAT gateways of the environment region: id, name, state, failure code/message, connectivity type,
            subnet, VPC, public and private IPs. Private subnets lose internet access when their NAT is not "available".
            limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            gateways, truncated = api.list_resources("describe_nat_gateways", "NatGateways",
                                                     api.filters(vpc_id=vpc_id), limit=limit)
            return page([generic_summary(gateway) for gateway in gateways], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_vpc_endpoints(vpc_id: str = "", service_name_contains: str = "", limit: int = 50,
                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the VPC endpoints of the environment region: id, type (Interface, Gateway, GatewayLoadBalancer),
            service name (e.g. com.amazonaws.us-east-1.ecr.dkr), state, subnets, route tables, security groups,
            private DNS enabled, DNS entries; the policy document. Use it when private subnets can't reach an AWS
            service. service_name_contains: case-insensitive substring. limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            endpoints, truncated = api.take("ec2", "describe_vpc_endpoints", "VpcEndpoints", api.clamp_limit(limit),
                                            predicate=lambda item: api.contains(item.get("ServiceName"),
                                                                                service_name_contains),
                                            Filters=api.filters(vpc_id=vpc_id))
            return page([generic_summary(endpoint) for endpoint in endpoints], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_reachability_analyses(limit: int = 20, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the existing VPC Reachability Analyzer analyses of the environment region, newest first: id, path id,
            status, path found, start date. Read one with ec2_get_reachability_analysis. These tools never start an
            analysis (that creates resources and costs money): start one in the console or CLI.
            limit: 1-500; truncated: more exist.
            """
            analyses, truncated = self.vpc(configuration_name).list_reachability_analyses(limit=limit)
            return page([{"id": analysis.get("NetworkInsightsAnalysisId"),
                          "path_id": analysis.get("NetworkInsightsPathId"), "status": analysis.get("Status"),
                          "network_path_found": analysis.get("NetworkPathFound"),
                          "start_date": to_snake(analysis.get("StartDate"))} for analysis in analyses], truncated)

        @self.registry.tool(read_only=True)
        def ec2_get_reachability_analysis(analysis_id: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an existing VPC Reachability Analyzer analysis: the path (source, destination, protocol, port), whether
            it is reachable, and the explanations of what blocks it (security group, NACL, route table, missing
            gateway...) with the forward path components. analysis_id: "nia-...", see ec2_list_reachability_analyses.
            """
            analysis, path = self.vpc(configuration_name).get_reachability_analysis(analysis_id)
            return {"id": analysis.get("NetworkInsightsAnalysisId"), "status": analysis.get("Status"),
                    "status_message": analysis.get("StatusMessage"),
                    "network_path_found": analysis.get("NetworkPathFound"),
                    "start_date": to_snake(analysis.get("StartDate")),
                    "path": to_snake({key: value for key, value in (path or {}).items() if key != "Tags"}),
                    "explanations": to_snake(analysis.get("Explanations", [])),
                    "forward_path_components": to_snake(analysis.get("ForwardPathComponents", [])),
                    "return_path_components": to_snake(analysis.get("ReturnPathComponents", []))}

        @self.registry.tool(read_only=True)
        def ec2_describe_instance_status(instance_ids: list[str],
                                         configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe the status of EC2 instances (also stopped ones): state, system and instance status checks with
            details (impaired / insufficient-data), EBS status, scheduled events (reboot, retirement, maintenance).
            Use it for unreachable or impaired instances. instance_ids: e.g. ["i-0123..."], up to 100.
            """
            statuses = self.vpc(configuration_name).describe_instance_status(instance_ids[:100])
            return {"items": [{"instance_id": status.get("InstanceId"),
                               "availability_zone": status.get("AvailabilityZone"),
                               "state": (status.get("InstanceState") or {}).get("Name"),
                               "system_status": to_snake(status.get("SystemStatus")),
                               "instance_status": to_snake(status.get("InstanceStatus")),
                               "attached_ebs_status": to_snake(status.get("AttachedEbsStatus")),
                               "events": to_snake(status.get("Events", []))} for status in statuses]}

        @self.registry.tool(read_only=True)
        def ec2_get_console_output(instance_id: str, latest: bool = True, max_chars: int = 20000,
                                   configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the serial console output of an EC2 instance (boot log, kernel panics, cloud-init errors), the last
            max_chars characters, with credentials scrubbed (keys, tokens, passwords). latest: the newest output
            (Nitro instances), else the last buffered 64 KB. max_chars: 1-200000.
            """
            output = self.vpc(configuration_name).get_console_output(instance_id, latest=latest, max_chars=max_chars)
            return to_snake(output)

        @self.registry.tool(read_only=True)
        def ec2_list_volumes(instance_id: str = "", state: str = "", limit: int = 50,
                             configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the EBS volumes of the environment region: id, name, state, size, type, IOPS, throughput, encryption and
            KMS key, AZ, attachments (instance, device, state, delete on termination), created time.
            instance_id: volumes attached to it. state: creating, available, in-use, deleting, error.
            limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            volumes, truncated = api.list_resources("describe_volumes", "Volumes",
                                                    api.filters(attachment__instance_id=instance_id, status=state),
                                                    limit=limit)
            return page([generic_summary(volume) for volume in volumes], truncated)

        @self.registry.tool(read_only=True)
        def ec2_list_snapshots(volume_id: str = "", state: str = "", limit: int = 50,
                               configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the EBS snapshots owned by the account in the environment region: id, name, volume, state, progress,
            size, encryption, start time, description. volume_id: snapshots of one volume.
            state: pending, completed, error. limit: 1-500; truncated: more exist.
            """
            api = self.vpc(configuration_name)
            snapshots, truncated = api.list_resources("describe_snapshots", "Snapshots",
                                                      api.filters(volume_id=volume_id, status=state), limit=limit,
                                                      OwnerIds=["self"])
            return page([generic_summary(snapshot) for snapshot in snapshots], truncated)
