"""
Standard EC2 maintainer.

"""
from typing import Union

from horey.aws_api.aws_services_entities.key_pair import KeyPair
from horey.h_logger import get_logger
from horey.aws_api.aws_services_entities.ec2_security_group import EC2SecurityGroup
from horey.infrastructure_api.ec2_api_configuration_policy import EC2APIConfigurationPolicy
from horey.aws_api.aws_services_entities.ec2_instance import EC2Instance
from horey.aws_api.aws_services_entities.elastic_address import ElasticAddress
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

    # pylint: disable=too-many-positional-arguments, too-many-arguments, too-many-locals, too-many-branches
    def provision_ubuntu_24_04_instance(self, name: str, security_groups=None, volume_size=None, key_name=None,
                                        instance_type=None, architecture="amd64", asynchronous=False,
                                        subnet_type="private",
                                        associate_public_ip_address=False,
                                        volume_encrypted=False,
                                        disable_api_termination=False,
                                        imdsv2_required=False,
                                        subnet_id=None):
        """
        Provision instance, unless an instance with this Name tag exists.

        An existing pending, running, stopping or stopped instance with this name is returned untouched:
        it is not started, modified or replaced. All the options below apply only when a new instance is created.

        :param asynchronous: return without waiting for the instance to run.
        :param instance_type: Default: t3a.medium (amd64), t4g.medium (arm64).
        :param architecture: amd64 or arm64.
        :param key_name: Default: a new key "key_<name>", its private key saved to Secrets Manager.
        :param name:
        :param security_groups: EC2SecurityGroup list.
        :param volume_size: GB, default 30.
        :param subnet_type: "private" - environment private subnets, "public" - environment public subnets.
        :param associate_public_ip_address: auto-assign a public IP to the primary network interface.
        :param volume_encrypted: encrypt the root volume.
        :param disable_api_termination: enable termination protection.
        :param imdsv2_required: require IMDSv2 tokens.
        :param subnet_id: explicit subnet id, must be one of the subnet_type subnets, e.g. "subnet-horey".
        :return:
        """

        if not security_groups:
            raise ValueError("security_groups were not set")

        if subnet_type == "private":
            subnets = self.environment_api.private_subnets
        elif subnet_type == "public":
            subnets = self.environment_api.public_subnets
        else:
            raise ValueError(f"subnet_type must be 'private' or 'public', got: '{subnet_type}'")

        if subnet_id is not None:
            subnets = [subnet for subnet in subnets if subnet.id == subnet_id]
            if not subnets:
                raise ValueError(f"Subnet '{subnet_id}' is not one of the environment {subnet_type} subnets")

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
        available_subnets = self.choose_subnets_with_instance_type_offerings(instance_type, subnets)
        if not available_subnets:
            raise RuntimeError(f"No environment {subnet_type} subnet{f' {subnet_id}' if subnet_id else 's'} "
                               f"in an availability zone offering instance type '{instance_type}'")

        ec2_instance.network_interfaces = [
            {
                "AssociatePublicIpAddress": associate_public_ip_address,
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
        if volume_encrypted:
            ec2_instance.block_device_mappings[0]["Ebs"]["Encrypted"] = True
        if disable_api_termination:
            ec2_instance.disable_api_termination = True
        if imdsv2_required:
            ec2_instance.metadata_options = {"HttpTokens": "required", "HttpEndpoint": "enabled"}
        ec2_instance.monitoring = {"Enabled": False}
        self.environment_api.aws_api.provision_ec2_instance(ec2_instance, wait_until_active=not asynchronous)
        return ec2_instance

    def provision_elastic_address(self, name: str, ec2_instance=None):
        """
        Allocate (if missing) an Elastic IP tagged Name=name in the environment region and,
        when ec2_instance is given, associate it with the instance.

        An address already associated with another instance or network interface raises RuntimeError:
        it is never re-associated silently. Nothing is released.

        :param name: Name tag value, e.g. "eip-horey".
        :param ec2_instance: EC2Instance to associate the address with.
        :return: ElasticAddress
        """

        elastic_address = ElasticAddress({})
        elastic_address.region = self.environment_api.region
        elastic_address.tags = [dict(tag) for tag in self.environment_api.configuration.tags
                                if tag["Key"] != "Name"]
        elastic_address.tags.append({
            "Key": "Name",
            "Value": name
        })
        self.environment_api.aws_api.provision_elastic_address(elastic_address)

        if ec2_instance is None:
            return elastic_address

        if not ec2_instance.id:
            raise ValueError(f"EC2 instance has no id, can not associate elastic address '{name}'")

        if elastic_address.instance_id == ec2_instance.id:
            logger.info(f"Elastic address '{name}' {elastic_address.public_ip} is already associated with "
                        f"{ec2_instance.id}")
            return elastic_address

        if elastic_address.association_id:
            raise RuntimeError(f"Elastic address '{name}' {elastic_address.public_ip} is associated with "
                               f"instance {elastic_address.instance_id}, network interface "
                               f"{elastic_address.network_interface_id}, expected instance {ec2_instance.id}")

        logger.info(f"Associating elastic address '{name}' {elastic_address.public_ip} with {ec2_instance.id}")
        self.environment_api.aws_api.associate_elastic_address(ec2_instance, elastic_address)

        filters = {"AllocationIds": [elastic_address.id]}
        addresses = self.environment_api.aws_api.ec2_client.get_region_elastic_addresses(
            self.environment_api.region, filters_req=filters)
        if len(addresses) != 1:
            raise RuntimeError(f"Expected to find single elastic address by {filters}, found: {len(addresses)}")
        elastic_address.update_from_raw_response(addresses[0].dict_src)
        return elastic_address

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
