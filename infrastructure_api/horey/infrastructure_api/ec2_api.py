"""
Standard EC2 maintainer.

"""
import ipaddress
from typing import Union

from horey.aws_api.aws_services_entities.key_pair import KeyPair
from horey.aws_api.aws_services_entities.managed_prefix_list import ManagedPrefixList
from horey.h_logger import get_logger
from horey.aws_api.aws_services_entities.ec2_security_group import EC2SecurityGroup
from horey.infrastructure_api.ec2_api_configuration_policy import EC2APIConfigurationPolicy
from horey.aws_api.aws_services_entities.ec2_instance import EC2Instance
from horey.aws_api.aws_services_entities.vpc_flow_log import VPCFlowLog
logger = get_logger()


class EC2API:
    """
    Manage ECS.

    """

    def __init__(self, configuration: EC2APIConfigurationPolicy, environment_api):
        self.configuration = configuration
        self.environment_api = environment_api

    def get_instances(self, tags_dict=None, update_info=True):
        """
        Get the environment VPC instances, all states (terminated ones are listed by AWS for about an hour).

        :param tags_dict: tag name to the list of accepted values, e.g. {"Name": ["instance-horey"]}.
            Tag values support "*" wildcards. None - all the VPC instances.
        :param update_info:
        :return:
        """

        tags_dict = tags_dict or {}
        for tag_name, tag_value in tags_dict.items():
            if not isinstance(tag_value, list):
                raise ValueError(f"Tag '{tag_name}' value is not list: '{tag_value}'")

        filters = {"Filters": [{"Name": f"tag:{tag_name}", "Values": values} for tag_name, values in tags_dict.items()] +
                              [{"Name": "vpc-id", "Values": [self.environment_api.vpc.id]}]
                   }

        logger.info(f"Searching for instances by filters: {filters}, {update_info=}")
        return self.environment_api.aws_api.ec2_client.get_region_instances(self.environment_api.region, filters=filters,
                                                                            update_info=update_info)

    def get_instance(self, name=None, update_info=True, tags_dict=None):
        """
        Get single instance.

        :param name: Name tag value.
        :param update_info:
        :param tags_dict: see get_instances. Used instead of name.
        :return:
        """

        if tags_dict is None:
            if name is None:
                raise ValueError("tags_dict and name are None")
            tags_dict = {"Name": [name]}

        ec2_instances = self.get_instances(tags_dict=tags_dict, update_info=update_info)
        if len(ec2_instances) != 1:
            raise RuntimeError(f"Expected to find single instance, found: {len(ec2_instances)}")
        return ec2_instances[0]

    def provision(self):
        """
        Provision ECS infrastructure.

        :return:
        """

        self.provision_security_group()

    def provision_security_group(self, name=None, description=None):
        """
        Provision log group.

        :param description:
        :param name:
        :return:
        """

        if not name:
            logger.error("Security group Name was not set, this is old style code")

        security_group = EC2SecurityGroup({})
        security_group.vpc_id = self.environment_api.vpc.id
        security_group.name = name or self.configuration.name
        security_group.description = description or security_group.name
        security_group.region = self.environment_api.region
        security_group.tags = [dict(tag) for tag in self.environment_api.configuration.tags
                               if tag["Key"] != "Name"]
        security_group.tags.append({
            "Key": "Name",
            "Value": security_group.name
        })

        self.environment_api.aws_api.provision_security_group(security_group, provision_rules=False)

        return security_group

    def get_security_group(self, name=None, group_id=None):
        """
        Get security group.

        :param group_id:
        :param name:
        :return:
        """
        if name:
            filters = {"Filters": [
                {"Name": "vpc-id", "Values": [self.environment_api.vpc.id]},
                {"Name": "group-name", "Values": [name]}
            ]}
        elif group_id:
            filters = {"Filters": [
                {"Name": "vpc-id", "Values": [self.environment_api.vpc.id]},
                {"Name": "group-id", "Values": [group_id]}
            ]}
        else:
            raise NotImplementedError("Name and group_id not set")
        security_groups = self.environment_api.aws_api.ec2_client.get_region_security_groups(
            self.environment_api.region,
            filters=filters)
        if len(security_groups) != 1:
            raise RuntimeError(f"Expected to find single security group, found: {len(security_groups)}")
        return security_groups[0]

    def get_ubuntu24_04_image(self, architecture="amd64"):
        """
        Get latest Ubuntu24.04 image in this region.

        :return:
        """

        param = self.environment_api.aws_api.ssm_client.get_region_parameter(self.environment_api.region,
                                                             f"/aws/service/canonical/ubuntu/server/24.04/stable/current/{architecture}/hvm/ebs-gp3/ami-id")

        filter_request = {"ImageIds": [param.value]}
        amis = self.environment_api.aws_api.ec2_client.get_region_amis(self.environment_api.region, custom_filters=filter_request)
        if len(amis) != 1:
            raise RuntimeError(f"Can not find single AMI using filter: {filter_request}")
        return amis[0]

    # pylint: disable=too-many-positional-arguments, too-many-arguments
    def provision_ubuntu_24_04_instance(self, name: str, security_groups=None, volume_size=None, key_name=None, instance_type=None, architecture="amd64", asynchronous=False):
        """
        Provision instance.

        :param asynchronous: return without waiting for the instance to run.
        :param instance_type: Default: t3a.medium (amd64), t4g.medium (arm64).
        :param architecture: amd64 or arm64.
        :param key_name: Default: a new key "key_<name>", its private key saved to Secrets Manager.
        :param name:
        :param security_groups: EC2SecurityGroup list.
        :param volume_size: GB, default 30.
        :return:
        """

        if not security_groups:
            raise ValueError("security_groups were not set")

        if instance_type is None:
            if architecture == "amd64":
                instance_type="t3a.medium"
            elif architecture == "arm64":
                instance_type="t4g.medium"
            else:
                raise NotImplementedError("Unsupported architecture")

        if key_name is None:
            key = self.provision_ssh_key(f"key_{name}")
            key_name = key.name

        ec2_instance = EC2Instance({})

        ec2_instance.image_id = self.get_ubuntu24_04_image(architecture=architecture).id
        ec2_instance.instance_type = instance_type

        ec2_instance.key_name = key_name
        ec2_instance.region = self.environment_api.region
        ec2_instance.min_count = 1
        ec2_instance.max_count = 1

        ec2_instance.tags = [dict(tag) for tag in self.environment_api.configuration.tags
                             if tag["Key"] != "Name"]
        ec2_instance.tags.append({
            "Key": "Name",
            "Value": name
        })

        ec2_instance.ebs_optimized = True
        ec2_instance.instance_initiated_shutdown_behavior = "stop"
        available_subnets = self.choose_subnets_with_instance_type_offerings(instance_type, self.environment_api.private_subnets)

        ec2_instance.network_interfaces = [
            {
                "AssociatePublicIpAddress": False,
                "DeleteOnTermination": True,
                "Description": "Primary network interface",
                "DeviceIndex": 0,
                "Groups": [
                    security_group.id for security_group in security_groups
                ],
                "Ipv6AddressCount": 0,
                "SubnetId": available_subnets[0].id,
                "InterfaceType": "interface",
            }
        ]

        ec2_instance.block_device_mappings = [
            {
                "DeviceName": "/dev/sda1",
                "Ebs": {
                    "DeleteOnTermination": True,
                    "VolumeSize": volume_size or 30,
                    "VolumeType": "gp3",
                },
            }
        ]
        ec2_instance.monitoring = {"Enabled": False}
        self.environment_api.aws_api.provision_ec2_instance(ec2_instance, wait_until_active=not asynchronous)
        return ec2_instance

    def choose_subnets_with_instance_type_offerings(self, instance_type, subnets):
        """
        Choose subnets with instance type offerings.

        :param instance_type:
        :param subnets:
        :return:
        """

        responses = self.environment_api.aws_api.ec2_client.describe_instance_type_offerings_raw(self.environment_api.region, instance_type=instance_type)
        available_zones = [response["Location"] for response in responses]
        return [subnet for subnet in subnets if subnet.availability_zone in available_zones]

    def start_instance(self, name=None):
        """
        Start EC2 instance and wait for it to run. Does nothing if it is running.

        :param name:
        :return:
        """

        if not name:
            raise NotImplementedError("Name was not set")
        ec2_instance = self.get_instance(name=name, update_info=True)
        if not ec2_instance:
            raise ValueError(f"Was not able to find instance by {name=}")

        if not ec2_instance.is_alive():
            self.environment_api.aws_api.ec2_client.start_instances([ec2_instance])

        return ec2_instance


    def stop_instance(self, name=None, asynchronous=True):
        """
        Stop EC2 instance.

        :param asynchronous:
        :param name:
        :return:
        """

        if not name:
            raise NotImplementedError("Name was not set")
        ec2_instance = self.get_instance(name=name, update_info=True)
        if not ec2_instance:
            raise ValueError(f"Was not able to find instance by {name=}")
        self.environment_api.aws_api.ec2_client.stop_instance(ec2_instance, asynchronous=asynchronous)
        return ec2_instance

    def provision_private_alb_security_group(self):
        """
        Provision internal ALB security group.

        :return:
        """

        return self.provision_security_group(f"sg_private_{self.environment_api.configuration.environment_level}-{self.environment_api.configuration.environment_name}-internal-alb",
                                      "Internal ALB security group")

    def provision_public_alb_security_group(self):
        """
        Provision External ALB security group.

        :return:
        """

        return self.provision_security_group(f"sg_public_{self.environment_api.configuration.environment_level}-{self.environment_api.configuration.environment_name}-internal-alb",
                                             "External ALB security group")

    def security_group_add_rule(self, destination_group: EC2SecurityGroup, source_group: Union[EC2SecurityGroup, str]=None, port_range=None):
        """
        Add rule to security group.
        :param destination_group:
        :param source_group:
        :param port_range:
        :return:
        """

        if not self.environment_api.aws_api.ec2_client.update_security_group_information(destination_group):
            raise RuntimeError("Failed to update security group information")

        if not port_range:
            raise NotImplementedError("port_range was not set")

        if not source_group:
            raise NotImplementedError("source_group was not set")

        source_group_id = None
        if isinstance(source_group, EC2SecurityGroup):
            source_group_id = source_group.id

        if isinstance(source_group, str):
            source_group_id = source_group


        desired_permission = {
            "IpProtocol": "tcp",
            "FromPort": port_range[0],
            "ToPort": port_range[1],
            "UserIdGroupPairs": [
                {
                    "GroupId": source_group_id,
                    "Description": f"{source_group_id} {port_range[0]}-{port_range[1]}"
                }
            ],
        }

        for permission in destination_group.ip_permissions:
            if permission.get("FromPort") == port_range[0] and \
                permission.get("ToPort") == port_range[1] and \
                permission.get("UserIdGroupPairs")[0].get("GroupId") == source_group_id:
                return True
        destination_group.ip_permissions.append(desired_permission)
        return self.environment_api.aws_api.ec2_client.provision_security_group(destination_group)

    def provision_ssh_key(self, name):
        """
        Standard.

        :return:
        """

        key_pair = KeyPair({})
        key_pair.name = name
        key_pair.key_type = "ed25519"
        key_pair.region = self.environment_api.region
        key_pair.tags = self.environment_api.get_tags_with_name(key_pair.name)

        self.environment_api.aws_api.provision_key_pair(key_pair, save_to_secrets_manager=True,
                                        secrets_manager_region=self.environment_api.region
                                            )

        return key_pair

    def dispose_instance(self, name=None, missing_ok=True):
        """
        Terminate EC2 instance.

        :param missing_ok:
        :param name:
        :return:
        """

        if not name:
            raise NotImplementedError("Name was not set")
        try:
            ec2_instance = self.get_instance(name=name, update_info=True)
        except RuntimeError as inst_err:
            if "found: 0" not in repr(inst_err) or not missing_ok:
                raise

            return True

        return self.environment_api.aws_api.ec2_client.dispose_instance(ec2_instance)

    FLOW_LOG_TRAFFIC_TYPES = ["ALL", "ACCEPT", "REJECT"]
    FLOW_LOG_DESTINATION_TYPES = ["cloud-watch-logs", "s3", "kinesis-data-firehose"]
    FLOW_LOG_AGGREGATION_INTERVALS = [60, 600]

    def check_resource_in_vpc(self, resource_id):
        """
        Flow logs are managed for the environment VPC resources only: the VPC, its subnets and network interfaces.

        :param resource_id: vpc-..., subnet-... or eni-...
        :return:
        """

        vpc_id = self.environment_api.vpc.id
        if resource_id == vpc_id:
            return

        ec2_client = self.environment_api.aws_api.ec2_client
        region = self.environment_api.region
        if resource_id.startswith("subnet-"):
            filters_req = {"Filters": [{"Name": "vpc-id", "Values": [vpc_id]},
                                       {"Name": "subnet-id", "Values": [resource_id]}]}
            if ec2_client.get_all_subnets(region=region, filters_req=filters_req, update_info=True):
                return
        elif resource_id.startswith("eni-"):
            filters_req = {"Filters": [{"Name": "vpc-id", "Values": [vpc_id]},
                                       {"Name": "network-interface-id", "Values": [resource_id]}]}
            if list(ec2_client.yield_network_interfaces(region=region, update_info=True, filters_req=filters_req)):
                return

        raise ValueError(f"Resource {resource_id} is not the environment VPC {vpc_id}, "
                         f"nor its subnet or network interface")

    def get_flow_logs(self, resource_ids=None):
        """
        Get the flow logs of the environment VPC resources.

        :param resource_ids: VPC, subnet or network interface ids of the environment VPC.
            None - the VPC and all its subnets.
        :return:
        """

        if resource_ids:
            for resource_id in resource_ids:
                self.check_resource_in_vpc(resource_id)
        else:
            vpc_id = self.environment_api.vpc.id
            subnets = self.environment_api.aws_api.ec2_client.get_all_subnets(
                region=self.environment_api.region, update_info=True,
                filters_req={"Filters": [{"Name": "vpc-id", "Values": [vpc_id]}]})
            resource_ids = [vpc_id] + [subnet.id for subnet in subnets]

        filters_req = {"Filters": [{"Name": "resource-id", "Values": list(resource_ids)}]}
        return self.environment_api.aws_api.ec2_client.get_region_flow_logs(self.environment_api.region,
                                                                            update_info=True,
                                                                            filters_req=filters_req)

    def get_flow_log(self, flow_log_id):
        """
        Get a flow log of the environment VPC resources by id.

        :param flow_log_id: fl-...
        :return:
        """

        flow_logs = self.environment_api.aws_api.ec2_client.get_region_flow_logs(
            self.environment_api.region, update_info=True, filters_req={"FlowLogIds": [flow_log_id]})
        if len(flow_logs) != 1:
            raise RuntimeError(f"Expected to find single flow log {flow_log_id}, found: {len(flow_logs)}")

        self.check_resource_in_vpc(flow_logs[0].resource_id)
        return flow_logs[0]

    # pylint: disable=too-many-positional-arguments, too-many-arguments
    def provision_flow_log(self, log_destination, resource_id=None, log_destination_type="cloud-watch-logs",
                           traffic_type="ALL", deliver_logs_permission_arn=None, log_format=None,
                           max_aggregation_interval=600, name=None):
        """
        Create a flow log, unless one with the same resource, traffic type and destination exists.

        :param log_destination: cloud-watch-logs: log group name or ARN, s3: bucket (folder) ARN,
            kinesis-data-firehose: delivery stream ARN.
        :param resource_id: the environment VPC (default), its subnet or network interface.
        :param log_destination_type: cloud-watch-logs | s3 | kinesis-data-firehose
        :param traffic_type: ALL | ACCEPT | REJECT
        :param deliver_logs_permission_arn: IAM role allowed to publish to the log group. Required for cloud-watch-logs.
        :param log_format: custom record format, e.g. "${srcaddr} ${dstaddr} ${action}". Default - AWS default format.
        :param max_aggregation_interval: seconds, 60 or 600.
        :param name: Name tag. Default: flow-log-<resource_id>-<traffic_type>.
        :return:
        """

        resource_id = resource_id or self.environment_api.vpc.id
        traffic_type = traffic_type.upper()
        if traffic_type not in self.FLOW_LOG_TRAFFIC_TYPES:
            raise ValueError(f"traffic_type must be one of {self.FLOW_LOG_TRAFFIC_TYPES}, received: {traffic_type}")
        if log_destination_type not in self.FLOW_LOG_DESTINATION_TYPES:
            raise ValueError(f"log_destination_type must be one of {self.FLOW_LOG_DESTINATION_TYPES}, "
                             f"received: {log_destination_type}")
        if max_aggregation_interval not in self.FLOW_LOG_AGGREGATION_INTERVALS:
            raise ValueError(f"max_aggregation_interval must be one of {self.FLOW_LOG_AGGREGATION_INTERVALS}, "
                             f"received: {max_aggregation_interval}")
        if not log_destination:
            raise ValueError("log_destination was not set")

        self.check_resource_in_vpc(resource_id)

        flow_log = VPCFlowLog({})
        flow_log.region = self.environment_api.region
        flow_log.resource_id = resource_id
        flow_log.traffic_type = traffic_type
        flow_log.log_destination_type = log_destination_type
        flow_log.log_format = log_format
        flow_log.max_aggregation_interval = max_aggregation_interval

        if log_destination_type == "cloud-watch-logs":
            if not deliver_logs_permission_arn:
                raise ValueError("deliver_logs_permission_arn (IAM role) is required for cloud-watch-logs destination")
            flow_log.deliver_logs_permission_arn = deliver_logs_permission_arn
            if log_destination.startswith("arn:"):
                flow_log.log_destination = log_destination
            else:
                flow_log.log_group_name = log_destination
        else:
            if not log_destination.startswith("arn:"):
                raise ValueError(f"log_destination must be an ARN for {log_destination_type}, "
                                 f"received: {log_destination}")
            flow_log.log_destination = log_destination

        flow_log.tags = [dict(tag) for tag in self.environment_api.configuration.tags if tag["Key"] != "Name"]
        flow_log.tags.append({"Key": "Name", "Value": name or f"flow-log-{resource_id}-{traffic_type.lower()}"})

        self.environment_api.aws_api.ec2_client.provision_flow_log(flow_log)
        return flow_log

    def dispose_flow_log(self, flow_log_id, missing_ok=True):
        """
        Delete a flow log of the environment VPC resources. The already delivered logs are kept.

        :param flow_log_id: fl-...
        :param missing_ok:
        :return:
        """

        try:
            flow_log = self.get_flow_log(flow_log_id)
        except RuntimeError as inst_err:
            if "found: 0" not in repr(inst_err) or not missing_ok:
                raise
            return False

        self.environment_api.aws_api.ec2_client.dispose_flow_logs([flow_log])
        return True

    def get_flow_logs_integration_template(self, flow_log_id, config_delivery_s3_destination_arn,
                                           integration_result_s3_destination_arn, partition_load_frequency="none",
                                           partition_start_date=None, partition_end_date=None):
        """
        Generate a CloudFormation template integrating an S3 destination flow log with Amazon Athena.

        :param flow_log_id: fl-..., a flow log with s3 destination.
        :param config_delivery_s3_destination_arn: S3 location the template is written to.
        :param integration_result_s3_destination_arn: S3 location of the Athena query results.
        :param partition_load_frequency: none | daily | weekly | monthly
        :param partition_start_date: datetime, with daily/weekly/monthly.
        :param partition_end_date: datetime, with daily/weekly/monthly.
        :return: presigned URL of the template.
        """

        flow_log = self.get_flow_log(flow_log_id)
        if flow_log.log_destination_type != "s3":
            raise ValueError(f"Flow log {flow_log_id} destination is {flow_log.log_destination_type}, "
                             f"Athena integration needs s3")

        return self.environment_api.aws_api.ec2_client.get_flow_logs_integration_template(
            flow_log, config_delivery_s3_destination_arn, integration_result_s3_destination_arn,
            partition_load_frequency=partition_load_frequency, partition_start_date=partition_start_date,
            partition_end_date=partition_end_date)

    PREFIX_LIST_ADDRESS_FAMILIES = {"IPv4": 4, "IPv6": 6}
    PREFIX_LIST_DEFAULT_MAX_ENTRIES = 10
    PREFIX_LIST_DESCRIPTION_MAX_LENGTH = 255
    PREFIX_LIST_DELETED_STATES = ["delete-in-progress", "delete-complete"]

    def get_prefix_lists(self, name=None, include_aws_managed=True, full_information=False):
        """
        Get the managed prefix lists of the environment region. Deleted ones are skipped.

        :param name: prefix list name, "*" wildcards allowed. None - all.
        :param include_aws_managed: also the AWS-managed lists, e.g. com.amazonaws.<region>.s3.
        :param full_information: also fetch the entries and associations (2 more requests per list).
        :return:
        """

        custom_filters = {"Filters": [{"Name": "prefix-list-name", "Values": [name]}]} if name else None
        prefix_lists = self.environment_api.aws_api.ec2_client.get_region_managed_prefix_lists(
            self.environment_api.region, full_information=False, custom_filters=custom_filters)
        prefix_lists = [prefix_list for prefix_list in prefix_lists
                        if prefix_list.state not in self.PREFIX_LIST_DELETED_STATES
                        and (include_aws_managed or not prefix_list.aws_managed)]
        for prefix_list in prefix_lists:
            prefix_list.region = self.environment_api.region
            if full_information:
                self.environment_api.aws_api.ec2_client.update_managed_prefix_list_full_information(prefix_list)
        return prefix_lists

    def get_prefix_list(self, name=None, prefix_list_id=None):
        """
        Get a managed prefix list of the environment region with its entries and associations.

        :param name: exact name. Names are not unique in AWS: several lists - error.
        :param prefix_list_id: pl-...
        :return:
        """

        if bool(name) == bool(prefix_list_id):
            raise ValueError("Set name or prefix_list_id")

        filter_name, value = ("prefix-list-name", name) if name else ("prefix-list-id", prefix_list_id)
        prefix_lists = self.environment_api.aws_api.ec2_client.get_region_managed_prefix_lists(
            self.environment_api.region, full_information=False,
            custom_filters={"Filters": [{"Name": filter_name, "Values": [value]}]})
        prefix_lists = [prefix_list for prefix_list in prefix_lists
                        if prefix_list.state not in self.PREFIX_LIST_DELETED_STATES]
        if len(prefix_lists) != 1:
            raise RuntimeError(f"Expected to find single prefix list {value}, found: {len(prefix_lists)}")

        prefix_list = prefix_lists[0]
        prefix_list.region = self.environment_api.region
        self.environment_api.aws_api.ec2_client.update_managed_prefix_list_full_information(prefix_list)
        return prefix_list

    def generate_prefix_list_entries(self, entries, address_family):
        """
        Validate and normalize the entries.

        :param entries: [{"cidr": "10.0.0.0/16", "description": "..."}], description optional.
        :param address_family: IPv4 | IPv6
        :return: list of ManagedPrefixList.Entry
        """

        if address_family not in self.PREFIX_LIST_ADDRESS_FAMILIES:
            raise ValueError(f"address_family must be one of {list(self.PREFIX_LIST_ADDRESS_FAMILIES)}, "
                             f"received: {address_family}")

        ret = []
        cidrs = set()
        for entry in entries:
            unknown_keys = set(entry) - {"cidr", "description"}
            if unknown_keys or "cidr" not in entry:
                raise ValueError(f"Prefix list entry must have 'cidr' and optional 'description', received: {entry}")
            try:
                network = ipaddress.ip_network(entry["cidr"], strict=True)
            except ValueError as inst_error:
                raise ValueError(f"Invalid CIDR '{entry['cidr']}': {inst_error}") from inst_error
            if network.version != self.PREFIX_LIST_ADDRESS_FAMILIES[address_family]:
                raise ValueError(f"CIDR {entry['cidr']} is not {address_family}")
            cidr = str(network)
            if cidr in cidrs:
                raise ValueError(f"Duplicate CIDR {cidr}")
            cidrs.add(cidr)

            description = entry.get("description") or None
            if description is not None and len(description) > self.PREFIX_LIST_DESCRIPTION_MAX_LENGTH:
                raise ValueError(f"CIDR {cidr} description is longer than {self.PREFIX_LIST_DESCRIPTION_MAX_LENGTH}")
            ret.append(ManagedPrefixList.Entry({"Cidr": cidr, "Description": description}
                                               if description is not None else {"Cidr": cidr}))
        return ret

    # pylint: disable=too-many-positional-arguments, too-many-arguments
    def provision_prefix_list(self, name, entries, max_entries=None, address_family="IPv4", declarative=False):
        """
        Create a customer managed prefix list in the environment region, tagged with the environment tags,
        or update the entries of the existing one with this name.

        :param name:
        :param entries: [{"cidr": "10.0.0.0/16", "description": "..."}], description optional.
        :param max_entries: Each security group rule referencing the list counts as max_entries rules.
            Default: new list - max(len(entries), 10); existing - kept, grown if the entries do not fit.
            Never shrunk.
        :param address_family: IPv4 | IPv6, of a new list.
        :param declarative: remove the existing entries not in entries. Default - only add/update descriptions.
        :return: the prefix list with its entries.
        """

        desired_entries = self.generate_prefix_list_entries(entries, address_family)

        try:
            existing = self.get_prefix_list(name=name)
        except RuntimeError as inst_err:
            if "found: 0" not in repr(inst_err):
                raise
            existing = None

        if existing is None:
            required_entries = len(desired_entries)
            current_max_entries = None
        else:
            if existing.aws_managed:
                raise ValueError(f"Prefix list {name} ({existing.id}) is AWS-managed, can not be changed")
            if existing.address_family != address_family:
                raise ValueError(f"Prefix list {name} ({existing.id}) address family is {existing.address_family}, "
                                 f"received: {address_family}")
            desired_cidrs = {entry.cidr for entry in desired_entries}
            required_entries = len(desired_entries) if declarative else \
                len(desired_cidrs | {entry.cidr for entry in existing.entries})
            current_max_entries = existing.max_entries

        if max_entries is None:
            max_entries = max(required_entries, current_max_entries or self.PREFIX_LIST_DEFAULT_MAX_ENTRIES)
        if max_entries < required_entries:
            raise ValueError(f"max_entries {max_entries} is less than the number of resulting entries "
                             f"{required_entries}")
        if current_max_entries is not None and max_entries < current_max_entries:
            raise ValueError(f"Prefix list {name} max_entries is {current_max_entries}, shrinking is not supported")

        prefix_list = ManagedPrefixList({})
        prefix_list.region = self.environment_api.region
        prefix_list.name = name
        prefix_list.address_family = address_family
        prefix_list.max_entries = max_entries
        prefix_list.entries = desired_entries
        prefix_list.tags = self.environment_api.get_tags_with_name(name)

        self.environment_api.aws_api.ec2_client.provision_managed_prefix_list(prefix_list, declarative=declarative)
        return self.get_prefix_list(prefix_list_id=prefix_list.id)

    def dispose_prefix_list(self, name=None, prefix_list_id=None, missing_ok=True):
        """
        Delete a customer managed prefix list of the environment region. Refused while security groups or
        route tables reference it.

        :param name:
        :param prefix_list_id: pl-...
        :param missing_ok:
        :return: False if it did not exist.
        """

        try:
            prefix_list = self.get_prefix_list(name=name, prefix_list_id=prefix_list_id)
        except RuntimeError as inst_err:
            if "found: 0" not in repr(inst_err) or not missing_ok:
                raise
            return False

        if prefix_list.aws_managed:
            raise ValueError(f"Prefix list {prefix_list.name} ({prefix_list.id}) is AWS-managed, can not be deleted")
        if prefix_list.associations:
            raise ValueError(f"Prefix list {prefix_list.name} ({prefix_list.id}) is referenced by: "
                             f"{[association.resource_id for association in prefix_list.associations]}")

        self.environment_api.aws_api.ec2_client.dispose_managed_prefix_list(prefix_list)
        return True
