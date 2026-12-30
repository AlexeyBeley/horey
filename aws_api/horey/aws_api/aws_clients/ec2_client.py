"""
AWS ec2 client to handle ec2 service API requests.
"""
# pylint: disable=too-many-lines
import datetime

import time
import base64

from horey.aws_api.aws_services_entities.subnet import Subnet
from horey.aws_api.aws_services_entities.ec2_instance import EC2Instance
from horey.aws_api.aws_services_entities.ec2_instance_type import EC2InstanceType
from horey.aws_api.aws_services_entities.ec2_volume import EC2Volume
from horey.aws_api.aws_services_entities.ec2_volume_modification import EC2VolumeModification
from horey.aws_api.aws_services_entities.vpc import VPC
from horey.aws_api.aws_services_entities.availability_zone import AvailabilityZone

from horey.aws_api.aws_services_entities.network_interface import NetworkInterface
from horey.aws_api.aws_services_entities.ec2_security_group import EC2SecurityGroup
from horey.aws_api.aws_services_entities.ec2_launch_template import EC2LaunchTemplate
from horey.aws_api.aws_services_entities.ec2_launch_template_version import (
    EC2LaunchTemplateVersion,
)
from horey.aws_api.aws_services_entities.ec2_spot_fleet_request import (
    EC2SpotFleetRequest,
)
from horey.aws_api.aws_services_entities.managed_prefix_list import ManagedPrefixList
from horey.aws_api.aws_services_entities.ami import AMI
from horey.aws_api.aws_services_entities.key_pair import KeyPair
from horey.aws_api.aws_services_entities.internet_gateway import InternetGateway
from horey.aws_api.aws_services_entities.vpc_peering import VPCPeering
from horey.aws_api.aws_services_entities.route_table import RouteTable
from horey.aws_api.aws_services_entities.elastic_address import ElasticAddress
from horey.aws_api.aws_services_entities.nat_gateway import NatGateway
from horey.aws_api.aws_services_entities.vpc_flow_log import VPCFlowLog

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.base_entities.aws_account import AWSAccount
from horey.aws_api.base_entities.region import Region

from horey.h_logger import get_logger

logger = get_logger()


class EC2Client(Boto3Client):
    """
    Client to handle specific aws service API calls.
    """

    def __init__(self, aws_account=None):
        client_name = "ec2"
        super().__init__(client_name, aws_account=aws_account)

    def yield_subnets(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all subnets.

        :return:
        """

        regional_fetcher_generator = self.yield_subnets_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            Subnet,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_subnets_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_subnets, "Subnets", filters_req=filters_req
        )

    def get_all_subnets(self, region=None, filters_req=None, update_info=False):
        """
        Get all subnets in all regions.
        :return:
        """

        return list(self.yield_subnets(region=region, filters_req=filters_req, update_info=update_info))

    def get_region_subnets(self, region, filters=None, filters_req=None):
        """
        Get region subnets.

        @param region:
        @param filters:
        @param filters_req:
        @return:
        """

        if filters is not None:
            logger.error("DEPRECATED, use filters_req instead")
            if filters_req is None:
                filters_req = {}
            filters_req["Filters"] = filters

        return list(self.yield_subnets(region=region, filters_req=filters_req))

    def get_all_vpcs(self, region=None, filters=None):
        """
        Get all interfaces in all regions.
        :return:
        """

        if region is not None:
            return self.get_region_vpcs(region, filters=filters)

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_vpcs(_region, filters=filters)

        return final_result

    def get_region_vpcs(self, region, filters=None):
        """
        Standard

        @param region:
        @param filters:
        @return:
        """

        final_result = []
        filters_req = {}
        if filters is not None:
            filters_req["Filters"] = filters

        for dict_src in self.execute(
                self.get_session_client(region=region).describe_vpcs, "Vpcs", filters_req=filters_req
        ):
            obj = VPC(dict_src)
            obj.region = region
            final_result.append(obj)
        return final_result

    def init_vpc_attributes(self, vpc, region=None):
        """
        Init DNS attributes.

        @param vpc:
        @return:
        :param region:
        """

        for attr_name in ["EnableDnsHostnames", "EnableDnsSupport"]:
            for value in self.execute(
                    self.get_session_client(region=region).describe_vpc_attribute,
                    attr_name,
                    filters_req={"Attribute": attr_name, "VpcId": vpc.id},
            ):
                vpc.init_default_attr(attr_name, value)

    def get_all_availability_zones(self, region=None):
        """
        Get all interfaces in all regions.
        :return:
        """

        if region is not None:
            return self.get_region_availability_zones(region)

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_availability_zones(_region)

        return final_result

    def get_region_availability_zones(self, region):
        """
        Standard

        @return:
        """

        final_result = []
        for dict_src in self.execute(
                self.get_session_client(region=region).describe_availability_zones, "AvailabilityZones"
        ):
            obj = AvailabilityZone(dict_src)
            final_result.append(obj)
        return final_result

    def yield_network_interfaces(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all volumes.

        :return:
        """

        regional_fetcher_generator = self.yield_network_interfaces_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            NetworkInterface,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_network_interfaces_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_network_interfaces, "NetworkInterfaces",
            filters_req=filters_req
        )

    def get_all_interfaces(self, region=None, update_info=False):
        """
        Get all interfaces in all regions.

        :return:
        """

        return list(self.yield_network_interfaces(region=region, update_info=update_info))

    def yield_instances(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all volumes.

        :return:
        """

        regional_fetcher_generator = self.yield_instances_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            EC2Instance,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_instances_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        for dict_reservations in self.execute(
                self.get_session_client(region=region).describe_instances, "Reservations", filters_req=filters_req
        ):
            yield from dict_reservations["Instances"]

    def get_all_instances(self, region=None):
        """
        Get all ec2 instances in current region.
        :return:
        """

        return list(self.yield_instances(region=region))

    def get_region_instances(self, region, filters=None, update_info=False):
        """
        Standard

        @param region:
        @param filters:
        @return:
        :param update_info:
        """

        return list(self.yield_instances(region=region, filters_req=filters, update_info=update_info))

    def yield_security_groups(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all volumes.

        :return:
        """

        regional_fetcher_generator = self.yield_security_groups_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            EC2SecurityGroup,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_security_groups_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_security_groups, "SecurityGroups",
            filters_req=filters_req
        )

    def get_all_security_groups(self):
        """
        Get all security groups in the region.
        :return:
        """

        return list(self.yield_security_groups())

    def get_region_security_groups(self, region, filters=None):
        """
        Standard.

        @param region:
        @param filters:
        @return:
        """

        return list(self.yield_security_groups(region=region, filters_req=filters))

    def update_security_group_information(self, security_group):
        """
        Update security group information.

        @param security_group:
        @return:
        """

        filters = {"Filters": [
            {
                "Name": "group-name",
                "Values": [
                    security_group.name,
                ],
            }
        ]}

        if security_group.vpc_id is not None:
            filters["Filters"].append({"Name": "vpc-id", "Values": [security_group.vpc_id]})

        security_groups = self.get_region_security_groups(
            security_group.region, filters=filters
        )
        if len(security_groups) > 1:
            raise ValueError(
                f"Found {len(security_groups)} > 1 security groups by filters {filters}"
            )
        if len(security_groups) == 0:
            return False

        security_group.update_from_raw_response(security_groups[0].dict_src)
        return True

    def provision_security_group(self, desired_security_group, provision_rules=True, force=False, declarative=False):
        """
        Create/modify security group.

        :param desired_security_group:
        :param provision_rules:
        :param force: Permit all rules deletion.
        :param declarative: Permit rules deletion. If not declarative - only adding rules permitted.
        :return:
        """

        existing_security_group = EC2SecurityGroup({})
        existing_security_group.name = desired_security_group.name
        existing_security_group.vpc_id = desired_security_group.vpc_id
        existing_security_group.region = desired_security_group.region
        if not self.update_security_group_information(existing_security_group):
            group_id = self.provision_security_group_raw(desired_security_group.region,
                                                         desired_security_group.generate_create_request()
                                                         )
            existing_security_group.id = group_id

        desired_security_group.id = existing_security_group.id

        create_tags, delete_tags = self.generate_tags_requests(existing_security_group, desired_security_group)

        if create_tags:
            self.create_tags_raw(create_tags, region=desired_security_group.region)

        if delete_tags and declarative:
            self.delete_tags_raw(delete_tags, region=desired_security_group.region)

        if not provision_rules:
            return

        self.provision_security_group_rules(existing_security_group, desired_security_group, declarative, force)

        self.update_security_group_information(desired_security_group)

    def provision_security_group_rules(self, existing_security_group, desired_security_group, declarative, force):
        """
        Provision rules.

        :param force:
        :param existing_security_group:
        :param desired_security_group:
        :param declarative:
        :return:
        """

        (
            add_request,
            revoke_request,
            update_rules_description,
        ) = existing_security_group.generate_modify_ip_permissions_requests(
            desired_security_group, force=force
        )

        if not declarative:
            # comments must be uniques
            revoke_by_comment_request = existing_security_group.generate_revoke_by_comment_requests(
                desired_security_group)
            if revoke_by_comment_request:
                self.revoke_security_group_ingress_raw(desired_security_group.region, revoke_by_comment_request)

        if add_request:
            self.authorize_security_group_ingress_raw(desired_security_group.region, add_request)

        if declarative and revoke_request:
            self.revoke_security_group_ingress_raw(desired_security_group.region, revoke_request)

        if update_rules_description:
            self.update_security_group_rule_descriptions_ingress_raw(desired_security_group.region,
                                                                     update_rules_description)

    def upsert_ip_permissions(self, security_group:EC2SecurityGroup, ip_permissions):
        """
        Update or insert.

        :param security_group:
        :param ip_permissions:
        :return:
        """
        if not self.update_security_group_information(security_group):
            raise ValueError(f"Security group '{security_group.name}' does not exist!")

        desired_split_permissions = security_group.split_permissions(ip_permissions)

        desired_permissions_by_comment = {security_group.get_permission_description(permission): permission for permission in desired_split_permissions}
        if len(desired_permissions_by_comment) != len(desired_split_permissions):
            raise ValueError(f"Multiple permissions with the same comment: {ip_permissions}")

        security_group_split_permissions = security_group.split_permissions(security_group.ip_permissions)
        for i, permission in enumerate(security_group_split_permissions):
            current_description = security_group.get_permission_description(permission)
            if current_description in desired_permissions_by_comment:
                security_group_split_permissions[i] = desired_permissions_by_comment[current_description]
                del desired_permissions_by_comment[current_description]

        security_group.ip_permissions = security_group_split_permissions + list(desired_permissions_by_comment.values())
        self.provision_security_group(security_group, provision_rules=True, declarative=True)

    def provision_security_group_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Creating security group {request_dict}")
        for group_id in self.execute(
                self.get_session_client(region=region).create_security_group, "GroupId", filters_req=request_dict
        ):
            self.clear_cache(EC2SecurityGroup)
            return group_id
        return None

    def raw_create_security_group(self, request_dict, region=None):
        """
        Old style function.
        To remove!

        @param request_dict:
        @return:
        :param region:
        """

        logger.info(f"Creating security group {request_dict}")
        for group_id in self.execute(
                self.get_session_client(region=region).create_security_group, "GroupId", filters_req=request_dict
        ):
            self.clear_cache(EC2SecurityGroup)
            return group_id

    def authorize_security_group_ingress(self, region, request_dict):
        """
        Old style. To remove!

        @param region:
        @param request_dict:
        @return:
        """
        try:
            return self.authorize_security_group_ingress_raw(region, request_dict)
        except Exception as inst_exception:
            if "The same permission must not appear multiple times" in repr(
                    inst_exception
            ):
                for request_ip_permission in request_dict["IpPermissions"]:
                    request_dict_tmp = {
                        "GroupId": request_dict["GroupId"],
                        "IpPermissions": [request_ip_permission],
                    }

                    self.authorize_security_group_ingress_raw(region, request_dict_tmp)
            else:
                raise

        return None

    def authorize_security_group_ingress_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        :param region:
        """
        logger.info(f"Authorizing security group ingress: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).authorize_security_group_ingress,
                "GroupId",
                filters_req=request_dict,
                raw_data=True,
        ):

            if "UnknownIpPermissions" in response:
                raise NotImplementedError(response)
            self.clear_cache(EC2SecurityGroup)
            return response
        return None

    def revoke_security_group_ingress_raw(self, region, request_dict):
        """
        Revoke permission

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Revoking security group ingress: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).revoke_security_group_ingress,
                "GroupId",
                filters_req=request_dict,
                raw_data=True,
        ):

            if "unknownIpPermissionSet" in response:
                raise RuntimeError(response)

            return response
        return None

    def update_security_group_rule_descriptions_ingress_raw(self, region, request_dict):
        """
        Update the rules descriptions

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Updating security group description ingress: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).update_security_group_rule_descriptions_ingress,
                "GroupId",
                filters_req=request_dict,
                raw_data=True,
        ):
            self.clear_cache(EC2SecurityGroup)
            return response

    def create_instance(self, request_dict, region=None):
        """
        Raw create instance request.

        @param request_dict:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).run_instances, "Instances", filters_req=request_dict
        ):
            self.clear_cache(EC2Instance)
            return response

    def create_key_pair(self, request_dict, region=None):
        """
        Raw create key_pair request.

        @param request_dict:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).create_key_pair, None, raw_data=True, filters_req=request_dict
        ):
            self.clear_cache(KeyPair)
            return response

    def request_spot_fleet_raw(self, request_dict, region=None):
        """
        Raw request spot fleet request.

        @param request_dict:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).request_spot_fleet,
                "SpotFleetRequestId",
                filters_req=request_dict,
        ):
            self.clear_cache(EC2SpotFleetRequest)
            return response

    def get_all_spot_fleet_requests(self, full_information=False):
        """
        Standard.

        @param full_information:
        @return:
        """

        final_result = []

        for _region in AWSAccount.get_aws_account().regions.values():
            region_results = self.get_region_spot_fleet_requests(_region, full_information=full_information)
            final_result += region_results

        return final_result

    def get_region_spot_fleet_requests(self, region, full_information=False):
        """
        Standard.

        :param full_information:
        :param region:
        :return:
        """

        final_result = []

        for ret in self.execute(
                self.get_session_client(region=region).describe_spot_fleet_requests, "SpotFleetRequestConfigs"
        ):
            obj = EC2SpotFleetRequest(ret)
            if full_information is True:
                raise NotImplementedError()

            final_result.append(obj)

        return final_result

    def cancel_spot_fleet_requests_raw(self, request, region=None):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """
        for response in self.execute(
                self.get_session_client(region=region).cancel_spot_fleet_requests, None, raw_data=True,
                filters_req=request
        ):
            self.clear_cache(EC2SpotFleetRequest)
            return response

    def get_all_ec2_launch_templates(self, full_information=False, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """

        final_result = []

        if region is not None:
            return self.get_region_launch_templates(
                region, full_information=full_information
            )

        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_launch_templates(
                _region, full_information=full_information
            )

        return final_result

    def get_region_launch_templates(
            self, region, full_information=False, custom_filters=None
    ):
        """
        Standard

        @param region:
        @param full_information:
        @param custom_filters:
        @return:
        """

        final_result = []
        logger.info(f"Fetching all launch templates from {region}")
        for ret in self.execute(
                self.get_session_client(region=region).describe_launch_templates,
                "LaunchTemplates",
                filters_req=custom_filters,
        ):
            obj = EC2LaunchTemplate(ret)
            obj.region = region
            if full_information is True:
                raise NotImplementedError()

            final_result.append(obj)
        return final_result

    def update_launch_template_information(self, launch_template: EC2LaunchTemplate):
        """
        Standard.

        :return:
        """

        ret = self.get_region_launch_templates(launch_template.region,
                                               custom_filters={"LaunchTemplateNames": [launch_template.name]})
        if len(ret) == 0:
            return False
        return launch_template.update_from_attrs(ret[0])

    def get_all_launch_template_versions(self, region=None):
        """
        Get all launch_template_versions in all regions.
        :return:
        """
        if region is not None:
            return self.get_region_launch_template_versions(region)

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_launch_template_versions(_region)

        return final_result

    def get_region_launch_template_versions(self, region, custom_filters=None):
        """
        Standard

        @param region:
        @param custom_filters:
        @return:
        """

        final_result = []

        def _callback_not_found_exception(exception_inst):
            return "NotFoundException" in repr(exception_inst)

        for dict_src in self.execute(
                self.get_session_client(region=region).describe_launch_template_versions,
                "LaunchTemplateVersions",
                filters_req=custom_filters,
                exception_ignore_callback=_callback_not_found_exception,
        ):
            obj = EC2LaunchTemplateVersion(dict_src)
            final_result.append(obj)
        return final_result

    def raw_create_managed_prefix_list(self, region, request, add_client_token=False):
        """
        Standard

        @param request:
        @param add_client_token:
        @return:
        :param region:
        """

        if add_client_token:
            if "ClientToken" not in request:
                request["ClientToken"] = request["PrefixListName"]

        for response in self.execute(
                self.get_session_client(region=region).create_managed_prefix_list, "PrefixList", filters_req=request
        ):
            self.clear_cache(ManagedPrefixList)
            return response

    def raw_modify_managed_prefix_list(self, region, request):
        """
        Standard

        @param request:
        @return:
        :param region:
        :param region:
        """

        logger.info(f"Modifying prefix list with request: {request}")
        for response in self.execute(
                self.get_session_client(region=region).modify_managed_prefix_list,
                "PrefixList",
                filters_req=request,
                exception_ignore_callback=lambda err_inst: "already exists" in repr(err_inst)
        ):
            self.clear_cache(ManagedPrefixList)
            return response

        return {}

    def raw_describe_managed_prefix_list(
            self, region, pl_id=None, prefix_list_name=None
    ):
        """
        Standard

        @param region:
        @param pl_id:
        @param prefix_list_name:
        @return:
        """

        if pl_id is None and prefix_list_name is None:
            raise ValueError("pl_id pr prefix_list_name must be specified")

        request = {}
        if pl_id is not None:
            request["PrefixListIds"] = [pl_id]

        if prefix_list_name is not None:
            request["Filters"] = [
                {"Name": "prefix-list-name", "Values": [prefix_list_name]}
            ]

        for response in self.execute(
                self.get_session_client(region=region).describe_managed_prefix_lists,
                "PrefixLists",
                filters_req=request,
        ):
            return response

    def get_managed_prefix_list(
            self, region, pl_id=None, name=None, full_information=True
    ):
        """
        Standard

        @param region:
        @param pl_id:
        @param name:
        @param full_information:
        @return:
        """

        response = self.raw_describe_managed_prefix_list(
            region, pl_id=pl_id, prefix_list_name=name
        )
        if response is None:
            return None
        obj = ManagedPrefixList(response)
        obj.region = region
        if full_information:
            self.update_managed_prefix_list_full_information(obj)
        return obj

    def update_managed_prefix_list_full_information(self, prefix_list):
        """
        Standard

        @param prefix_list:
        @return:
        :param region:
        """

        def _ignore_unsupported_operation_callback(exception_instance):
            """
            Callback for ignoring exception.

            @param exception_instance:
            @return:
            """
            exception_message = repr(exception_instance)
            if (
                    "UnsupportedOperation" in exception_message
                    and "AWS-managed prefix list" in exception_message
            ):
                return True
            return False

        filters_req = {"PrefixListId": prefix_list.id}
        for associations_response in self.execute(
                self.get_session_client(region=prefix_list.region).get_managed_prefix_list_associations,
                "PrefixListAssociations",
                filters_req=filters_req,
                exception_ignore_callback=_ignore_unsupported_operation_callback,
        ):
            prefix_list.add_association_from_raw_response(associations_response)

        for entries_response in self.execute(
                self.get_session_client(region=prefix_list.region).get_managed_prefix_list_entries,
                "Entries",
                filters_req=filters_req,
        ):
            prefix_list.add_entry_from_raw_response(entries_response)

    def get_all_managed_prefix_lists(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """

        if region is not None:
            return self.get_region_managed_prefix_lists(
                region, full_information=full_information
            )

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_managed_prefix_lists(
                _region, full_information=full_information
            )
        return final_result

    def get_region_managed_prefix_lists(
            self, region, full_information=True, custom_filters=None
    ):
        """
        Standard

        @param custom_filters:
        @param region:
        @param full_information:
        @return:
        """
        final_result = []

        for response in self.execute(
                self.get_session_client(region=region).describe_managed_prefix_lists,
                "PrefixLists",
                filters_req=custom_filters,
        ):
            obj = ManagedPrefixList(response)
            if full_information is True:
                self.update_managed_prefix_list_full_information(obj)

            final_result.append(obj)

        return final_result

    def provision_vpc(self, vpc):
        """
        Standard

        @param vpc:
        @return:
        """

        lst_vpcs = self.get_all_vpcs(region=vpc.region)
        for vpc_exists in lst_vpcs:
            if vpc_exists.get_tagname(ignore_missing_tag=True) == vpc.get_tagname():
                if vpc_exists.cidr_block != vpc.cidr_block:
                    raise RuntimeError(
                        f"VPC {vpc_exists.name} exists with different cidr_block {vpc_exists.cidr_block} != {vpc.cidr_block}"
                    )
                vpc.id = vpc_exists.id
                for request in vpc_exists.generate_modify_vpc_attribute_requests(desired=vpc):
                    self.modify_vpc_attribute_raw(vpc.region, request)
                return

        if vpc.id is None:
            response = self.provision_vpc_raw(vpc.region, vpc.generate_create_request())
            vpc.update_from_raw_create(response)

            for request in vpc.generate_modify_vpc_attribute_requests():
                self.modify_vpc_attribute_raw(vpc.region, request)

    def provision_vpc_raw(self,region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).create_vpc, "Vpc", filters_req=request
        ):
            self.clear_cache(VPC)
            return response
        return None

    def modify_vpc_attribute_raw(self, region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """
        logger.info(f"Modifying VPC {request}")
        for response in self.execute(
                self.get_session_client(region=region).modify_vpc_attribute, None, filters_req=request, raw_data=True
        ):
            self.clear_cache(VPC)
            return response

    def provision_subnets(self, subnets):
        """
        Standard.

        @param subnets:
        @return:
        """

        for subnet in subnets[1:]:
            if subnet.region.region_mark != subnets[0].region.region_mark:
                raise RuntimeError("All subnets should be in one region")

        region_subnets = self.get_region_subnets(subnets[0].region)
        for subnet in subnets:
            for region_subnet in region_subnets:
                if (
                        region_subnet.get_tagname(ignore_missing_tag=True)
                        == subnet.get_tagname()
                ):
                    if region_subnet.cidr_block != subnet.cidr_block:
                        raise RuntimeError(
                            f"Subnet {subnet.get_tagname()} exists with different cidr_block {region_subnet.cidr_block} != {subnet.cidr_block}"
                        )
                    subnet.update_from_raw_create(region_subnet.dict_src)

        for subnet in subnets:
            if subnet.id is not None:
                continue
            try:
                response = self.provision_subnet_raw(subnet.region, subnet.generate_create_request())
                subnet.id = response["SubnetId"]
            except Exception as exception_inst:
                if "conflicts with another subnet" in repr(exception_inst):
                    logger.warning(
                        f"{subnet.generate_create_request()}: {repr(exception_inst)}"
                    )
                    continue
                raise

    def dispose_subnets(self, subnets):
        """
        Standard.

        @param subnets:
        @return:
        """

        if not subnets:
            return True

        for subnet in subnets[1:]:
            if subnet.region.region_mark != subnets[0].region.region_mark:
                raise RuntimeError("All subnets should be in one region")

        region_subnets = self.get_region_subnets(subnets[0].region)
        for subnet in subnets:
            for region_subnet in region_subnets:
                if (
                        region_subnet.get_tagname(ignore_missing_tag=True)
                        == subnet.get_tagname()
                ):
                    if region_subnet.cidr_block != subnet.cidr_block:
                        raise RuntimeError(
                            f"Subnet {subnet.get_tagname()} exists with different cidr_block {region_subnet.cidr_block} != {subnet.cidr_block}"
                        )
                    subnet.update_from_raw_create(region_subnet.dict_src)

        for subnet in subnets:
            if subnet.id is None:
                raise RuntimeError(f"Subnet ID is None for subnet {subnet.get_tagname()}")

            self.delete_subnet_raw(subnet.region, {"SubnetId": subnet.id})

        return True

    def delete_subnet_raw(self, region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """

        logger.info(f"Deleting subnet {request}")

        for response in self.execute(
                self.get_session_client(region=region).delete_subnet, None, raw_data=True, filters_req=request
        ):
            self.clear_cache(Subnet)
            return response

        return None

    def dispose_route_tables(self, route_tables):
        """
        Standard.

        @param route_tables:
        @return:
        """

        if len(route_tables) == 0:
            return True

        for route_table in route_tables[1:]:
            if route_table.region.region_mark != route_tables[0].region.region_mark:
                raise RuntimeError("All route_tables should be in one region")

        region_route_tables = self.get_region_route_tables(route_tables[0].region)
        for route_table in route_tables:
            for region_route_table in region_route_tables:
                if (
                        region_route_table.get_tagname(ignore_missing_tag=True)
                        == route_table.get_tagname()
                ):
                    if region_route_table.vpc_id != route_table.vpc_id:
                        raise RuntimeError(
                            f"Subnet {route_table.get_tagname()} exists with different vpc_id {region_route_table.vpc_id} != {route_table.vpc_id}"
                        )
                    route_table.update_from_raw_response(region_route_table.dict_src)

        for route_table in route_tables:
            if route_table.id is None:
                raise RuntimeError(f"Route_table ID is None for route_table {route_table.get_tagname()}")

            self.delete_route_table_raw(route_table.region, {"RouteTableId": route_table.id})

        return True

    def delete_route_table_raw(self, region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """

        logger.info(f"Deleting route table {request}")

        for response in self.execute(
                self.get_session_client(region=region).delete_route_table, None, raw_data=True, filters_req=request
        ):
            self.clear_cache(RouteTable)
            return response

        return None

    def dispose_security_groups(self, security_groups):
        """
        Standard.

        @param security_groups:
        @return:
        """

        if len(security_groups) == 0:
            return True

        for security_group in security_groups[1:]:
            if security_group.region.region_mark != security_groups[0].region.region_mark:
                raise RuntimeError("All security_groups should be in one region")

        region_security_groups = self.get_region_security_groups(security_groups[0].region)
        for security_group in security_groups:
            for region_security_group in region_security_groups:
                if (
                        region_security_group.get_tagname(ignore_missing_tag=True)
                        == security_group.get_tagname()
                ):
                    security_group.id = region_security_group.id

        for security_group in security_groups:
            if security_group.id is None:
                raise RuntimeError(f"security_group ID is None for security_group {security_group.get_tagname()}")

            self.delete_security_group_raw(security_group.region, {"GroupId": security_group.id})
        return True

    def delete_security_group_raw(self, region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """

        logger.info(f"Deleting security_group {request}")

        for response in self.execute(
                self.get_session_client(region=region).delete_security_group, None, raw_data=True, filters_req=request
        ):
            self.clear_cache(EC2SecurityGroup)
            return response

        return None

    def provision_subnet_raw(self, region, request):
        """
        Standard.

        @param request:
        @return:
        :param region:
        """

        logger.info(f"Provisioning subnet: {request}")

        for response in self.execute(
                self.get_session_client(region=region).create_subnet, "Subnet", filters_req=request
        ):
            self.clear_cache(Subnet)
            return response

        return None

    def provision_managed_prefix_list(self, managed_prefix_list, declarative=False):
        """
        Provisioning managed prefix list: create, or grow MaxEntries and add (declarative: also remove) entries.
        Waits for the change to complete.

        @param managed_prefix_list:
        @param declarative: Remove the entries missing in managed_prefix_list.
        @return:
        """

        logger.info(
            f"Manged prefix list '{managed_prefix_list.name}' in region '{managed_prefix_list.region.region_mark}'"
        )
        raw_region_pl = self.raw_describe_managed_prefix_list(
            managed_prefix_list.region, prefix_list_name=managed_prefix_list.name
        )

        if raw_region_pl is None:
            response = self.raw_create_managed_prefix_list(managed_prefix_list.region,
                                                           managed_prefix_list.generate_create_request()
                                                           )
            self.clear_cache(ManagedPrefixList)
            managed_prefix_list.update_from_raw_create(response)
            self.wait_for_managed_prefix_list_state(managed_prefix_list, ["create-complete"])
            return None

        region_object = ManagedPrefixList(raw_region_pl)
        region_object.region = managed_prefix_list.region

        if managed_prefix_list.max_entries is not None and managed_prefix_list.max_entries > region_object.max_entries:
            self.raw_modify_managed_prefix_list(managed_prefix_list.region,
                                                region_object.generate_resize_request(managed_prefix_list.max_entries))
            self.wait_for_managed_prefix_list_state(region_object, ["modify-complete"])

        self.update_managed_prefix_list_full_information(region_object)

        request = region_object.get_entries_modify_request(
            managed_prefix_list, declarative
        )
        if request is not None:
            self.raw_modify_managed_prefix_list(managed_prefix_list.region, request)
            self.wait_for_managed_prefix_list_state(region_object, ["modify-complete"])
            self.clear_cache(ManagedPrefixList)

        managed_prefix_list.update_from_raw_create(region_object.dict_src)
        return None

    def update_managed_prefix_list_information(self, managed_prefix_list):
        """
        Refresh the prefix list attributes (state, version, max entries) by id.

        @param managed_prefix_list:
        @return: False if it does not exist.
        """

        filters_req = {"Filters": [{"Name": "prefix-list-id", "Values": [managed_prefix_list.id]}]}
        for response in self.execute(
                self.get_session_client(region=managed_prefix_list.region).describe_managed_prefix_lists,
                "PrefixLists",
                filters_req=filters_req,
        ):
            managed_prefix_list.dict_src = response
            managed_prefix_list.update_from_raw_create(response)
            return True
        return False

    def wait_for_managed_prefix_list_state(self, managed_prefix_list, desired_states, timeout=300):
        """
        Wait for create/modify/delete to complete. A deleted prefix list may disappear from describe - counts as
        delete-complete.

        @param managed_prefix_list:
        @param desired_states: e.g. ["modify-complete"]
        @param timeout:
        @return:
        """

        def _update(prefix_list):
            if self.update_managed_prefix_list_information(prefix_list):
                return True
            if "delete-complete" in desired_states:
                return False
            raise RuntimeError(f"Prefix list {prefix_list.id} disappeared while waiting for {desired_states}")

        self.wait_for_status(managed_prefix_list, _update, desired_states, None,
                             ["create-failed", "modify-failed", "restore-failed", "delete-failed"], timeout=timeout)

    def dispose_managed_prefix_list(self, managed_prefix_list, wait=True):
        """
        Delete a customer managed prefix list. AWS refuses while security groups or route tables reference it.

        @param managed_prefix_list:
        @param wait: until delete-complete.
        @return:
        """

        logger.info(f"Deleting managed prefix list {managed_prefix_list.id} ({managed_prefix_list.name})")
        response = self.raw_delete_managed_prefix_list(managed_prefix_list.region,
                                                       managed_prefix_list.generate_dispose_request())
        if response:
            managed_prefix_list.update_from_raw_create(response)
        if wait:
            self.wait_for_managed_prefix_list_state(managed_prefix_list, ["delete-complete"])
        return response

    def raw_delete_managed_prefix_list(self, region, request):
        """
        Standard

        @param region:
        @param request: {"PrefixListId": ...}
        @return:
        """

        for response in self.execute(
                self.get_session_client(region=region).delete_managed_prefix_list, "PrefixList", filters_req=request
        ):
            self.clear_cache(ManagedPrefixList)
            return response
        return None

    def yield_amis(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all amis.

        :return:
        """

        regional_fetcher_generator = self.yield_amis_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            AMI,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_amis_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_images, "Images", filters_req=filters_req
        )

    def get_all_amis(self, region=None):
        """
        Self explanatory.

        @param region:
        @return:
        """

        return list(self.yield_amis(region=region))

    def get_region_amis(self, region, custom_filters=None):
        """
        Standard.

        @param region:
        @param custom_filters:
        @return:
        """

        return list(self.yield_amis(region=region, filters_req=custom_filters))

    def create_image(self, instance: EC2Instance, timeout=600):
        """
        Create ec2 image from an instance.

        @param instance:
        @param timeout:
        @return:
        """

        ami_id = self.create_image_raw(instance.generate_create_image_request())
        filter_request = {"ImageIds": [ami_id]}

        amis = self.get_region_amis(instance.region, custom_filters=filter_request)
        if len(amis) != 1:
            raise RuntimeError(filter_request)
        new_ami = amis[0]

        logger.info(f"Starting waiting loop for ami to become ready: {new_ami.id}")

        self.wait_for_status(
            new_ami,
            self.update_image_information,
            [new_ami.State.AVAILABLE],
            [new_ami.State.PENDING],
            [
                new_ami.State.INVALID,
                new_ami.State.DEREGISTERED,
                new_ami.State.TRANSIENT,
                new_ami.State.FAILED,
                new_ami.State.ERROR,
            ],
            timeout=timeout,
        )
        return new_ami

    def create_image_raw(self, request_dict, region=None):
        """
        Create image from dict request.

        @param request_dict:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).create_image, "ImageId", filters_req=request_dict
        ):
            return response

    def create_snapshots(self, instance):
        """
        Create a snapshot of the instacne.

        @param instance:
        @return:
        """

        start = datetime.datetime.now()
        ret = self.create_snapshots_raw(instance.region, instance.generate_create_snapshots_request())
        end = datetime.datetime.now()
        logger.info(f"Snapshot creation took {end - start}")
        return ret

    def create_snapshots_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        :param region:
        """
        return list(
            self.execute(
                self.get_session_client(region=region).create_snapshots, "Snapshots", filters_req=request_dict
            )
        )

    def get_all_key_pairs(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """
        if region is not None:
            return self.get_region_key_pairs(region, full_information=full_information)

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_key_pairs(
                _region, full_information=full_information
            )
        return final_result

    def get_region_key_pairs(self, region, full_information=True):
        """
        Standard

        @param region:
        @param full_information:
        @return:
        """
        final_result = []

        for response in self.execute(self.get_session_client(region=region).describe_key_pairs, "KeyPairs"):
            obj = KeyPair(response)
            if full_information is True:
                pass

            final_result.append(obj)

        return final_result

    def dispose_key_pairs(self, key_pairs):
        """
        Standard

        @param key_pairs:
        @return:
        """

        for key_pair in key_pairs:
            logger.info(f"Deleting key_pair in {key_pair.region.region_mark} {key_pair.id=}")
            for response in self.execute(self.get_session_client(region=key_pair.region).delete_key_pair, None,
                                         raw_data=True,
                                         filters_req={"KeyPairId": key_pair.id}):
                logger.info(response)

        return True

    def get_all_internet_gateways(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """
        if region is not None:
            return self.get_region_internet_gateways(
                region, full_information=full_information
            )

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_internet_gateways(
                _region, full_information=full_information
            )
        return final_result

    def get_region_internet_gateways(
            self, region, full_information=True, custom_filters=None, filters_req=None
    ):
        """
        Standard

        @param custom_filters:
        @param filters_req:
        @param region:
        @param full_information:
        @return:
        """
        final_result = []
        if custom_filters:
            raise DeprecationWarning("Use 'filters_req' instead")

        for response in self.execute(
                self.get_session_client(region=region).describe_internet_gateways,
                "InternetGateways",
                filters_req=filters_req,
        ):
            obj = InternetGateway(response)
            obj.region = region
            if full_information is True:
                pass

            final_result.append(obj)

        return final_result

    def update_internet_gateway_information(self, internet_gateway: InternetGateway):
        """
        Standard.

        :param internet_gateway:
        :return:
        """

        region_objects = self.get_region_internet_gateways(internet_gateway.region, filters_req={
            "Filters": [{"Name": "tag:name", "Values": [internet_gateway.get_tagname()]}]})
        if len(region_objects) > 1:
            raise RuntimeError(f"Was not expected to find 1 region object. Found: {len(region_objects)}")
        if not region_objects:
            return False

        internet_gateway.update_from_raw_response(region_objects[0].dict_src)
        return True

    def get_all_vpc_peerings(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """
        if region is not None:
            return self.get_region_vpc_peerings(
                region, full_information=full_information
            )

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_vpc_peerings(
                _region, full_information=full_information
            )
        return final_result

    def get_region_vpc_peerings(self, region, full_information=True):
        """
        Standard

        @param region:
        @param full_information:
        @return:
        """
        final_result = []

        for response in self.execute(
                self.get_session_client(region=region).describe_vpc_peering_connections, "VpcPeeringConnections"
        ):
            obj = VPCPeering(response)
            if full_information is True:
                pass

            final_result.append(obj)

        return final_result

    def yield_route_tables(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all route_tables.

        :return:
        """

        regional_fetcher_generator = self.yield_route_tables_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            RouteTable,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_route_tables_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_route_tables, "RouteTables", filters_req=filters_req
        )

    def get_all_route_tables(self, region=None):
        """
        Standard

        @param region:
        @return:
        """

        return list(self.yield_route_tables(region=region))

    def get_region_route_tables(self, region, update_info=False):
        """
        Standard

        @param region:
        @param update_info:
        @return:
        """

        return list(self.yield_route_tables(region=region, update_info=update_info))

    def get_all_elastic_addresses(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """
        if region is not None:
            return self.get_region_elastic_addresses(
                region, full_information=full_information
            )

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_elastic_addresses(
                _region, full_information=full_information
            )
        return final_result

    def get_region_elastic_addresses(self, region, full_information=True, filters_req=None):
        """
        Standard.

        :param region:
        :param full_information:
        :param filters_req:
        :return:
        """

        final_result = []

        for response in self.execute(self.get_session_client(region=region).describe_addresses, "Addresses",
                                     filters_req=filters_req):
            obj = ElasticAddress(response)
            if full_information is True:
                pass

            final_result.append(obj)

        return final_result

    def get_all_nat_gateways(self, full_information=True, region=None):
        """
        Standard

        @param full_information:
        @param region:
        @return:
        """
        if region is not None:
            return self.get_region_nat_gateways(
                region, full_information=full_information
            )

        final_result = []
        for _region in AWSAccount.get_aws_account().regions.values():
            final_result += self.get_region_nat_gateways(
                _region, full_information=full_information
            )
        return final_result

    def get_region_nat_gateways(
            self,
            region,
            full_information=True,
            filters_req=None,
    ):
        """
        Standard

        @param custom_filters:
        @param region:
        @param full_information:
        @return:
        """
        final_result = []

        for response in self.execute(
                self.get_session_client(region=region).describe_nat_gateways, "NatGateways", filters_req=filters_req
        ):
            obj = NatGateway(response)
            obj.region = region
            if full_information is True:
                pass

            final_result.append(obj)

        return final_result

    def provision_internet_gateway(self, internet_gateway):
        """
        Create and/or attach internet_gateway

        @param internet_gateway:
        @return:
        """
        region_gateways = self.get_region_internet_gateways(internet_gateway.region)
        for region_gateway in region_gateways:
            if (
                    region_gateway.get_tagname(ignore_missing_tag=True)
                    == internet_gateway.get_tagname()
            ):
                internet_gateway.id = region_gateway.id
                break

        if internet_gateway.id is None:
            try:
                response = self.provision_internet_gateway_raw(
                    internet_gateway.generate_create_request()
                )
                internet_gateway.id = response["InternetGatewayId"]
                region_gateway = InternetGateway(response)
            except Exception as exception_inst:
                logger.warning(
                    f"{internet_gateway.generate_create_request()}: {repr(exception_inst)}"
                )
                raise

        attachment_vpc_ids = [att["VpcId"] for att in internet_gateway.attachments]
        for vpc_id in attachment_vpc_ids:
            if vpc_id in [att["VpcId"] for att in region_gateway.attachments]:
                attachment_vpc_ids.remove(vpc_id)

        for attachment_vpc_id in attachment_vpc_ids:
            request = {
                "InternetGatewayId": internet_gateway.id,
                "VpcId": attachment_vpc_id,
            }
            self.attach_internet_gateway_raw(internet_gateway.region, request)

    def provision_internet_gateway_raw(self, request, region=None):
        """
        Standard

        @param request:
        @return:
        :param region:
        """
        for response in self.execute(
                self.get_session_client(region=region).create_internet_gateway, "InternetGateway", filters_req=request
        ):
            self.clear_cache(InternetGateway)
            return response

    def dispose_internet_gateway(self, inet_gateway, force=True):
        """
        Standard

        @param inet_gateway:
        @return:
        :param force:
        """
        region = inet_gateway.region
        if region is None:
            raise ValueError("Region was not set")

        if inet_gateway.id is None:
            if not self.update_internet_gateway_information(inet_gateway):
                return True

        if inet_gateway.attachments:
            if force:
                for attachment in inet_gateway.attachments:
                    logger.info(f"Detaching internet gateway: {inet_gateway.id}, {attachment['VpcId']}")
                    for _ in self.execute(self.get_session_client(region=region).detach_internet_gateway, None,
                                          raw_data=True, filters_req={"InternetGatewayId": inet_gateway.id,
                                                                      "VpcId": attachment["VpcId"]}):
                        break
            else:
                raise RuntimeError(f"{inet_gateway.attachments=}")

        logger.info(f"Disposing internet gateway: {inet_gateway.id}")
        for response in self.execute(
                self.get_session_client(region=region).delete_internet_gateway, None, raw_data=True,
                filters_req={"InternetGatewayId": inet_gateway.id}
        ):
            self.clear_cache(InternetGateway)
            return response

    def attach_internet_gateway_raw(self, region, request):
        """
        Standard

        @param request:
        @return:
        :param region:
        """
        logger.info(request)
        for response in self.execute(
                self.get_session_client(region=region).attach_internet_gateway, "ResponseMetadata", filters_req=request
        ):
            return response

    def provision_elastic_address(self, elastic_address):
        """
        Standard

        @param elastic_address:
        @return:
        """

        region_elastic_addresses = self.get_region_elastic_addresses(
            elastic_address.region
        )
        for region_elastic_address in region_elastic_addresses:
            if (
                    region_elastic_address.get_tagname(ignore_missing_tag=True)
                    == elastic_address.get_tagname()
            ):
                elastic_address.update_from_raw_response(
                    region_elastic_address.dict_src
                )
                return

        try:
            response = self.provision_elastic_address_raw(elastic_address.region,
                                                          elastic_address.generate_create_request()
                                                          )
            del response["ResponseMetadata"]
            elastic_address.update_from_raw_response(response)
        except Exception as exception_inst:
            repr_exception_inst = repr(exception_inst)
            logger.warning(repr_exception_inst)
            raise

    def provision_elastic_address_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        for response in self.execute(
                self.get_session_client(region=region).allocate_address, "", filters_req=request_dict, raw_data=True
        ):
            return response

    def dispose_elastic_addresses(self, elastic_address):
        """
        Standard
        :param elastic_address:
        :return:
        """
        logger.info(f"Disposing elastic address: {elastic_address.id}")
        request_dict = {"AllocationId": elastic_address.id}
        for response in self.execute(
                self.get_session_client(region=elastic_address.region).release_address, None, filters_req=request_dict,
                raw_data=True
        ):
            return response

    def update_vpc_peering_information(self, vpc_peering):
        """
        Standard.

        :param vpc_peering:
        :return:
        """

        region_vpc_peerings = self.get_region_vpc_peerings(vpc_peering.region)
        for region_vpc_peering in region_vpc_peerings:
            if region_vpc_peering.get_status() in [
                region_vpc_peering.Status.DELETED,
                region_vpc_peering.Status.DELETING,
            ]:
                continue
            if (
                    region_vpc_peering.vpc_id not in [vpc_peering.vpc_id, vpc_peering.peer_vpc_id]
            ):
                continue

            if (
                    region_vpc_peering.peer_vpc_id not in [vpc_peering.vpc_id, vpc_peering.peer_vpc_id]
            ):
                continue

            vpc_peering.update_from_raw_response(region_vpc_peering.dict_src)
            return True

        return False

    def provision_vpc_peering(self, desired_vpc_peering):
        """
        Request peering and accept on the other end.

        @param desired_vpc_peering:
        @return:
        """
        current_peering = VPCPeering(desired_vpc_peering.convert_to_dict(), from_cache=True)
        if not self.update_vpc_peering_information(current_peering):
            response = self.provision_vpc_peering_raw(desired_vpc_peering.region,
                                                      desired_vpc_peering.generate_create_request()
                                                      )
            current_peering.update_from_raw_response(response)

        if current_peering.get_status() in [
            current_peering.Status.INITIATING_REQUEST,
            current_peering.Status.PENDING_ACCEPTANCE,
        ]:
            for _ in range(20):
                try:
                    self.accept_vpc_peering_connection_raw(current_peering.peer_region,
                                                           current_peering.generate_accept_request()
                                                           )
                    break
                except Exception as exception_inst:
                    repr_exception_inst = repr(exception_inst)
                    if "does not exist" not in repr_exception_inst:
                        raise
                time.sleep(5)
            else:
                raise TimeoutError("accept_vpc_peering_connection_raw")

        create_tags, delete_tags = self.generate_tags_requests(current_peering, desired_vpc_peering)
        if delete_tags:
            self.delete_tags_raw(delete_tags, region=desired_vpc_peering.region)
        if create_tags:
            self.create_tags_raw(create_tags, region=desired_vpc_peering.region)

        self.update_vpc_peering_information(desired_vpc_peering)
        if desired_vpc_peering.get_status() not in [
            desired_vpc_peering.Status.ACTIVE,
            desired_vpc_peering.Status.PROVISIONING,
        ]:
            raise NotImplementedError(desired_vpc_peering.get_status())

    def provision_vpc_peering_raw(self, region, request_dict):
        """
        create_vpc_peering_connection

        @param request_dict:
        @return:
        """
        logger.info(f"Creating VPC Peering: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_vpc_peering_connection,
                "VpcPeeringConnection",
                filters_req=request_dict,
        ):
            return response

    def accept_vpc_peering_connection_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """
        for response in self.execute(
                self.get_session_client(region=region).accept_vpc_peering_connection,
                "VpcPeeringConnection",
                filters_req=request_dict,
        ):
            return response

    def find_launch_template(self, region, launch_template_name=None, launch_template_id=None):
        """
        By name for now.

        :param region:
        :param launch_template_name:
        :param launch_template_id:
        :return:
        """

        if launch_template_id is not None:
            custom_filters = {"LaunchTemplateIds": [launch_template_id]}
        elif launch_template_name is not None:
            custom_filters = {"LaunchTemplateNames": [launch_template_name]}
        else:
            raise RuntimeError("One must exist: name or id")

        region_objects = self.get_region_launch_templates(
            region,
            custom_filters=custom_filters,
        )

        if len(region_objects) > 1:
            raise RuntimeError("len(region_objects) > 1")

        return region_objects[0] if region_objects else None

    def find_region_launch_template_version(self, launch_template):
        """
        Find the latest version.

        @param launch_template:
        @return:
        """
        region_objects = self.get_region_launch_template_versions(
            launch_template.region,
            custom_filters={
                "LaunchTemplateName": launch_template.name,
                "Versions": ["$Latest"],
            },
        )

        if len(region_objects) > 1:
            raise RuntimeError("len(region_objects) > 1")

        return region_objects[0] if region_objects else None

    def provision_launch_template(self, launch_template: EC2LaunchTemplate):
        """
        Standard

        @param launch_template:
        @return:
        """

        current_launch_template_version = self.find_region_launch_template_version(
            launch_template
        )
        if current_launch_template_version is not None:
            provision_version_request = (
                current_launch_template_version.generate_create_request(launch_template)
            )
            if provision_version_request:
                response = self.provision_launch_template_version_raw(launch_template.region,
                    provision_version_request
                )
                current_launch_template_version.update_from_raw_response(response)
                request = launch_template.generate_modify_launch_template_request(
                    str(current_launch_template_version.version_number)
                )
                response = self.modify_launch_template_raw(launch_template.region, request)
                launch_template.update_from_raw_response(response)
            else:
                region_object = self.find_launch_template(launch_template.region,
                                                          launch_template_name=launch_template.name)
                launch_template.update_from_raw_response(region_object.dict_src)
            return

        response = self.provision_launch_template_raw(launch_template.region,
            launch_template.generate_create_request()
        )

        launch_template.update_from_raw_response(response)

    def provision_launch_template_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """
        logger.info(f"Creating Launch Template: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_launch_template,
                "LaunchTemplate",
                filters_req=request_dict,
        ):
            return response

    def provision_launch_template_version_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """
        logger.info(f"Creating Launch Template Version: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_launch_template_version,
                None,
                raw_data=True,
                filters_req=request_dict,
        ):
            if "Warning" in str(response):
                raise RuntimeError(response)
            return response["LaunchTemplateVersion"]

    def modify_launch_template_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        logger.info(f"Modifying Launch Template Version: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).modify_launch_template,
                "LaunchTemplate",
                filters_req=request_dict,
        ):
            return response
        return None

    def update_nat_gateway_information(self, nat_gateway):
        """
        Standard.

        :param nat_gateway:
        :return:
        """

        region_gateways = self.get_region_nat_gateways(nat_gateway.region)

        for region_gateway in region_gateways:
            if region_gateway.get_state() not in [
                region_gateway.State.AVAILABLE,
                region_gateway.State.PENDING,
            ]:
                continue
            if (
                    region_gateway.get_tagname(ignore_missing_tag=True)
                    == nat_gateway.get_tagname()
            ):
                nat_gateway.update_from_raw_response(region_gateway.dict_src)
                return True

        return False

    def provision_nat_gateway(self, nat_gateway):
        """
        Standard

        @param nat_gateway:
        @return:
        """

        if self.update_nat_gateway_information(nat_gateway):
            return

        try:
            response = self.provision_nat_gateway_raw(nat_gateway.region,
                                                      nat_gateway.generate_create_request()
                                                      )
            nat_gateway.update_from_raw_response(response)
        except Exception as exception_inst:
            logger.warning(repr(exception_inst))
            raise

    def provision_nat_gateway_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        for response in self.execute(
                self.get_session_client(region=region).create_nat_gateway, "NatGateway", filters_req=request_dict
        ):
            return response

    def dispose_nat_gateway(self, nat_gateway, dry_run=False):
        """
        Standard

        @param nat_gateway:
        @param dry_run:
        @return:
        """

        return self.dispose_nat_gateway_raw(nat_gateway.region, nat_gateway.generate_dispose_request(dry_run=dry_run))

    def dispose_nat_gateway_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """
        for response in self.execute(
                self.get_session_client(region=region).delete_nat_gateway, "NatGatewayId", filters_req=request_dict
        ):
            return response

    def update_route_table_information(self, route_table: RouteTable):
        """
        Standard.

        :param route_table:
        :return:
        """

        filters_req = {"Filters": [
            {
                "Name": f"tag:{route_table.get_tag_key('name')}",
                "Values": [
                    route_table.get_tagname()
                ]
            },
        ]}
        region_route_tables = list(
            self.yield_route_tables(region=route_table.region, update_info=True, filters_req=filters_req))
        if not region_route_tables:
            return False

        if len(region_route_tables) > 1:
            raise ValueError(f"Found > 1 route tables using filter: {filters_req}")
        route_table.update_from_raw_response(region_route_tables[0].dict_src)
        return True

    def provision_route_table(self, route_table: RouteTable, declarative=False):
        """
        Standard

        :param route_table:
        :param declarative:
        :return:
        """

        current_route_table = RouteTable({})
        current_route_table.region = route_table.region
        current_route_table.tags = route_table.tags
        if not self.update_route_table_information(current_route_table):
            response = self.provision_route_table_raw(route_table.region,
                                                      route_table.generate_create_request()
                                                      )
            current_route_table.update_from_raw_response(response)
        create_tags_request, delete_tags_request = self.generate_tags_requests(current_route_table, route_table)
        if create_tags_request:
            self.clear_cache(RouteTable)
            self.create_tags_raw(create_tags_request)
        if declarative and delete_tags_request:
            self.clear_cache(RouteTable)
            self.delete_tags_raw(delete_tags_request)

        create_requests, replace_requests, delete_requests = current_route_table.generate_change_route_requests(
            route_table)
        for create_request in create_requests:
            self.create_route_raw(current_route_table.region, create_request)
        if declarative:
            for replace_request in replace_requests:
                self.replace_route_raw(current_route_table.region, replace_request)
            for delete_request in delete_requests:
                self.delete_route_raw(current_route_table.region, delete_request)

        disassociate, associate = current_route_table.generate_route_table_association_requests(route_table)
        if disassociate:
            raise RuntimeError("Route table disassociation without immediate association must be done manually")
        if associate:
            # pylint: disable = unsubscriptable-object
            if not self.replace_route_table_association(current_route_table.region, associate["SubnetId"],
                                                        associate["RouteTableId"]):
                self.associate_route_table_raw(current_route_table.region, associate)

        self.update_route_table_information(route_table)

    def replace_route_table_association(self, region, subnet_id, route_table_id):
        """
        Find associated route table and replace the association

        :return:
        """

        filters_req = {"Filters": [
            {
                "Name": "association.subnet-id",
                "Values": [
                    subnet_id
                ]
            },
        ]}

        subnet_associated_route_tables = list(
            self.yield_route_tables(region, filters_req=filters_req))

        if not subnet_associated_route_tables:
            return False

        if len(subnet_associated_route_tables) > 1:
            raise ValueError(f"Found more than 1 associated route table for subnet {filters_req}")

        if subnet_associated_route_tables[0].id == route_table_id:
            raise NotImplementedError("todo: Need to check if return")

        for existing_association in subnet_associated_route_tables[0].associations:
            existing_association_subnet_id = existing_association.get("SubnetId")
            if existing_association_subnet_id is None:
                if existing_association.get("Main") is not True:
                    raise RuntimeError(f"Unknown association state: {existing_association}")

            if existing_association_subnet_id == subnet_id:
                replace_request = {"AssociationId": existing_association["RouteTableAssociationId"],
                                   "RouteTableId": route_table_id}
                self.replace_route_table_association_raw(region, replace_request)
                return True
        raise RuntimeError(
            f"Was mot able to find association in the route table: {subnet_associated_route_tables[0].associations}")

    def generate_tags_requests(self, current_object, desired_object):
        """
        Create, modify or delete tags.

        :param current_object:
        :param desired_object:
        :return:
        """

        to_del = []
        to_create = []
        for tag in current_object.tags:
            if tag not in desired_object.tags:
                to_del.append(tag)

        for tag in desired_object.tags:
            if tag not in current_object.tags:
                to_create.append(tag)
        create_request = None if not to_create else {"Resources": [current_object.id], "Tags": to_create}
        delete_request = None if not to_del else {"Resources": [current_object.id], "Tags": to_del}
        return create_request, delete_request

    def add_routes(self, route_table):
        """
        Create route table routes.

        @param route_table:
        @return:
        """

        region_route_tables = self.get_region_route_tables(route_table.region)
        for region_route_table in region_route_tables:
            if (
                    region_route_table.get_tagname(ignore_missing_tag=True)
                    == route_table.get_tagname()
            ):
                break
        else:
            raise RuntimeError(f"Can not find route table: {route_table.get_tagname()}")

        requests, _, _ = region_route_table.generate_change_route_requests(route_table)
        for request in requests:
            self.create_route_raw(route_table.region, request)

    def provision_route_table_raw(self, region, request_dict):
        """
        Standard.

        :param request_dict:
        :param region:
        :return:
        """

        for response in self.execute(
                self.get_session_client(region=region).create_route_table, "RouteTable", filters_req=request_dict
        ):
            self.clear_cache(RouteTable)
            return response

    def associate_route_table_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        logger.info(f"Associating route table: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).associate_route_table, "AssociationId", filters_req=request_dict
        ):
            self.clear_cache(RouteTable)
            return response

    def replace_route_table_association_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        logger.info(f"Replace route table association: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).replace_route_table_association, None, raw_data=True,
                filters_req=request_dict
        ):
            self.clear_cache(RouteTable)
            return response

    def create_route_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Creating route {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_route, "Return", filters_req=request_dict,
                instant_raise=True,
        ):
            self.clear_cache(RouteTable)
            return response

    def replace_route_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Replacing route {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).replace_route, None, filters_req=request_dict, raw_data=True
        ):
            self.clear_cache(RouteTable)
            return response

    def delete_route_raw(self, region, request_dict):
        """
        Standard.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Deleting route {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).delete_route, None, filters_req=request_dict, raw_data=True
        ):
            self.clear_cache(RouteTable)
            return response

    def get_region_ec2_instances(self, region, custom_filters=None):
        """
        Standard

        @param custom_filters:
        @param region:
        @return:
        """
        final_result = []
        for instance in self.execute(
                self.get_session_client(region=region).describe_instances, "Reservations", filters_req=custom_filters
        ):
            final_result.extend(instance["Instances"])
        return [EC2Instance(instance) for instance in final_result]

    def provision_ec2_instance(
            self, ec2_instance: EC2Instance, wait_until_active=False, tagname_uid=True,
    ):
        """
        Provision EC2 instance if not exists.

        :param ec2_instance:
        :param wait_until_active:
        :param tagname_uid:
        :return:
        """

        if tagname_uid:
            filter_by_tag = {
                "Filters": [{"Name": "tag:Name", "Values": [ec2_instance.get_tagname()]}]
            }
            region_ec2_instances = self.get_region_ec2_instances(
                ec2_instance.region, custom_filters=filter_by_tag
            )
            for region_ec2_instance in region_ec2_instances:
                if region_ec2_instance.get_state() not in [
                    region_ec2_instance.State.RUNNING,
                    region_ec2_instance.State.PENDING,
                ]:
                    continue

                if (
                        region_ec2_instance.get_tagname(ignore_missing_tag=True)
                        == ec2_instance.get_tagname()
                ):
                    ec2_instance.update_from_raw_response(region_ec2_instance.dict_src)
                    return

                raise RuntimeError("Filter by tag Name did not work.")

        try:
            response = self.provision_ec2_instance_raw(ec2_instance.region,
                ec2_instance.generate_create_request()
            )
            ec2_instance.update_from_raw_response(response)
        except Exception as exception_inst:
            logger.warning(repr(exception_inst))
            raise

        if wait_until_active:
            try:
                self.wait_for_status(
                    ec2_instance,
                    self.update_instance_information,
                    [ec2_instance.State.RUNNING],
                    [ec2_instance.State.PENDING],
                    [
                        ec2_instance.State.SHUTTING_DOWN,
                        ec2_instance.State.TERMINATED,
                        ec2_instance.State.STOPPING,
                        ec2_instance.State.STOPPED,
                    ],
                )
            except Exception as error_instance:
                logger.error(repr(error_instance))
                time.sleep(30)
                self.wait_for_status(
                    ec2_instance,
                    self.update_instance_information,
                    [ec2_instance.State.RUNNING],
                    [ec2_instance.State.PENDING],
                    [
                        ec2_instance.State.SHUTTING_DOWN,
                        ec2_instance.State.TERMINATED,
                        ec2_instance.State.STOPPING,
                        ec2_instance.State.STOPPED,
                    ],
                )

    def update_instance_information(self, instance: EC2Instance):
        """
        Standard

        @param instance:
        @return:
        """

        filters = {"Filters": [{"Name": "instance-id", "Values": [instance.id]}]}
        instance_new = self.get_region_instances(instance.region, filters=filters)[0]
        return instance.update_from_raw_response(instance_new.dict_src)

    def update_image_information(self, ami: AMI):
        """
        Standard

        @param ami:
        @return:
        """
        filter_request = {"ImageIds": [ami.id]}
        amis = self.get_region_amis(ami.region, custom_filters=filter_request)
        if len(amis) != 1:
            raise RuntimeError(filter_request)

        ami_new = amis[0]

        ami.update_from_raw_response(ami_new.dict_src)

    def provision_ec2_instance_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        for response in self.execute(
                self.get_session_client(region=region).run_instances, "Instances", filters_req=request_dict
        ):
            return response
        return None

    def update_key_pair_information(self, key_pair: KeyPair):
        """
        Standard.

        :param key_pair:
        :return:
        """

        region_key_pairs = self.get_region_key_pairs(key_pair.region)
        for region_key_pair in region_key_pairs:
            if region_key_pair.name == key_pair.name:
                key_pair.update_from_raw_response(region_key_pair.dict_src)
                return True
        return False

    def provision_key_pair(self, key_pair: KeyPair):
        """
        Standard

        @param key_pair:
        @return:
        """
        region_key_pairs = self.get_region_key_pairs(key_pair.region)
        for region_key_pair in region_key_pairs:
            if region_key_pair.name == key_pair.name:
                key_pair.id = region_key_pair.id
                return None

        response = self.provision_key_pair_raw(key_pair.region, key_pair.generate_create_request())
        key_pair.update_from_raw_response(response)
        return response

    def provision_key_pair_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        logger.info(f"Provisioning key_pair: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_key_pair, None, filters_req=request_dict, raw_data=True
        ):
            return response
        return None

    def associate_elastic_address_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        """

        for response in self.execute(
                self.get_session_client(region=region).associate_address, None, filters_req=request_dict, raw_data=True
        ):
            return response

    @staticmethod
    def generate_user_data(user_data):
        """
        Standard

        @param user_data:
        @return:
        """
        return base64.b64encode(user_data.encode()).decode("ascii")

    @staticmethod
    def generate_user_data_from_file(file_path):
        """
        Standard

        @param file_path:
        @return:
        """
        with open(file_path, encoding="utf-8") as file_handler:
            user_data = file_handler.read()
        return base64.b64encode(user_data.encode()).decode("ascii")

    def dispose_launch_template(self, launch_template):
        """
        Standard

        @param launch_template:
        @return:
        """

        self.dispose_launch_template_raw(launch_template.region, launch_template.generate_dispose_request())

    def dispose_launch_template_raw(self, region, request_dict):
        """
        Standard

        @param request_dict:
        @return:
        :param region:
        """

        for response in self.execute(
                self.get_session_client(region=region).delete_launch_template,
                "LaunchTemplate",
                filters_req=request_dict,
                exception_ignore_callback=lambda x: "NotFoundException" in repr(x),
        ):
            return response

    def dispose_instance(self, instance: EC2Instance, dry_run=False):
        """
        Standard

        @param instance:
        @param dry_run:
        @return:
        """

        self.dispose_instance_raw(instance.region, instance.generate_dispose_request(dry_run=dry_run))

    def dispose_instance_raw(self, region, request_dict):
        """
        Standard.

        @param request_dict:
        @return:
        """

        for response in self.execute(
                self.get_session_client(region=region).terminate_instances,
                "TerminatingInstances",
                filters_req=request_dict,
        ):
            return response
        raise RuntimeError(f"Failed to terminate instance: {request_dict}")

    def stop_instance(self, ec2_instance, asynchronous=False):
        """
        Stop the instance. Wait for stopped state.

        :param asynchronous:
        :param ec2_instance:
        :return:
        """

        if ec2_instance.region is None:
            raise ValueError("Region ws not set")

        list(self.execute(self.get_session_client(region=ec2_instance.region).stop_instances, "StoppingInstances",
                          filters_req={"InstanceIds": [ec2_instance.id], "Force": True}))

        if not asynchronous:
            self.wait_for_status(
            ec2_instance,
            self.update_instance_information,
            [ec2_instance.State.STOPPED],
            [ec2_instance.State.RUNNING,
             ec2_instance.State.PENDING,
             ec2_instance.State.SHUTTING_DOWN,
             ec2_instance.State.STOPPING],
            [
                ec2_instance.State.TERMINATED
            ],
        )

    def update_volume_information(self, volume):
        """
        Update current status.

        :param volume:
        :return:
        """

        if volume.id is not None:
            filters_req = {"Filters": [{"Name": "volume-id", "Values": [volume.id]}]}
        else:
            filters_req = {"Filters": [{"Name": "tag:Name", "Values": [volume.get_tagname()]}]}

        lst_ret = list(self.yield_volumes(region=volume.region, filters_req=filters_req))

        if len(lst_ret) > 1:
            raise RuntimeError(f"Found more then 1 ec2 volume with filter: {filters_req}")

        if len(lst_ret) == 1:
            volume.update_from_raw_response(lst_ret[0].dict_src)
            return

        if volume.id:
            raise RuntimeError(f"Didn't find volume by id: {filters_req}")

    def update_modification_information(self, modification):
        """
        Update modification from AWS

        :param modification:
        :return:
        """
        ret = self.get_region_volume_modifications(modification.region, filters_req={"Filters": [
            {
                "Name": "volume-id",
                "Values": [
                    modification.volume_id,
                ]
            },
        ]})

        if len(ret) == 0:
            return False
        if len(ret) > 1:
            raise ValueError(f"found more then a single modification for volume id: {modification.volume_id}")

        modification.update_from_raw_response(ret[0].dict_src)
        return True

    def provision_volume(self, desired_volume):
        """
        Standard.

        :param desired_volume:
        :return:
        """
        current_volume = EC2Volume({})
        current_volume.id = desired_volume.id
        current_volume.tags = desired_volume.tags
        current_volume.region = desired_volume.region
        self.update_volume_information(current_volume)

        if current_volume.id is None:
            response = self.create_volume_raw(desired_volume.region, desired_volume.generate_create_request())
            desired_volume.update_from_raw_response(response)
            self.wait_for_status(
                desired_volume,
                self.update_volume_information,
                [desired_volume.State.AVAILABLE, desired_volume.State.IN_USE],
                [desired_volume.State.CREATING, desired_volume.State.DELETING],
                [
                    desired_volume.State.DELETED,
                    desired_volume.State.ERROR,
                ]
            )
            current_volume = desired_volume

        if current_volume.get_state() == current_volume.State.CREATING:
            self.wait_for_status(
                current_volume,
                self.update_volume_information,
                [current_volume.State.AVAILABLE, current_volume.State.IN_USE],
                [current_volume.State.CREATING],
                [
                    current_volume.State.DELETED,
                    current_volume.State.ERROR,
                ]
            )
        elif current_volume.get_state() not in [current_volume.State.AVAILABLE, current_volume.State.IN_USE]:
            raise ValueError(f"Volume '{current_volume.id}' is in {current_volume.get_state()} state")
        request = current_volume.generate_modify_request(desired_volume)
        if request is not None:
            response = self.modify_volume_raw(current_volume.region, request)
            modification = EC2VolumeModification(response)
            modification.region = current_volume.region
            modification.volume_id = current_volume.id
            self.wait_for_status(modification, self.update_modification_information, [modification.State.COMPLETED],
                                 [modification.State.OPTIMIZING, modification.State.MODIFYING],
                                 [modification.State.FAILED], timeout=30 * 60)

        self.update_volume_information(desired_volume)

    def create_volume_raw(self, region, dict_request):
        """
        Standard.

        :param dict_request:
        :return:
        """

        for response in self.execute(self.get_session_client(region=region).create_volume, None, raw_data=True,
                                     filters_req=dict_request):
            del response["ResponseMetadata"]
            self.clear_cache(EC2Volume)
            return response
        return None

    def modify_volume_raw(self, region, dict_request):
        """
        Standard.

        :param dict_request:
        :return:
        """

        for response in self.execute(self.get_session_client(region=region).modify_volume, "VolumeModification",
                                     filters_req=dict_request, instant_raise=True):
            self.clear_cache(EC2Volume)
            return response
        return None

    def dispose_volume(self, volume):
        """
        Dispose EC2 volume.

        :param volume:
        :return:
        """

        if volume.region is None:
            raise ValueError("Region was not set")

        self.update_volume_information(volume)
        if volume.id is None:
            return None

        for response in self.execute(self.get_session_client(region=volume.region).delete_volume, None, raw_data=True,
                                     filters_req={"VolumeId": volume.id}):
            self.clear_cache(volume.__class__)
            return response

    def dispose_vpc(self, vpc):
        """
        Dispose EC2 volume.

        :param vpc:
        :return:
        """

        lst_vpcs = self.get_all_vpcs(region=vpc.region)
        for vpc_exists in lst_vpcs:
            if vpc_exists.get_tagname(ignore_missing_tag=True) == vpc.get_tagname():
                if vpc_exists.cidr_block != vpc.cidr_block:
                    raise RuntimeError(
                        f"Disposing VPC {vpc_exists.name} exists with different cidr_block {vpc_exists.cidr_block} != {vpc.cidr_block}"
                    )
                request = {"VpcId": vpc_exists.id}
                break
        else:
            return True

        for response in self.execute(self.get_session_client(region=vpc.region).delete_vpc, None, raw_data=True,
                                     filters_req=request):
            self.clear_cache(VPC)
            return response

    def attach_volume(self, volume, device_name, instance_id):
        """
        Attach if not attached.

        :return:
        """

        if volume.region is None:
            raise ValueError("Region was not set")

        if volume.id is None:
            self.update_volume_information(volume)

        for attachment in volume.attachments:
            current_attachment_instance_id = attachment["InstanceId"]
            if current_attachment_instance_id == instance_id:
                current_attachment_device_name = attachment["Device"]
                if current_attachment_device_name == device_name:
                    return True

                raise RuntimeError(f"Volume must be attached to {instance_id}: {device_name}, but attached to"
                                   f" {current_attachment_instance_id}: {current_attachment_device_name}")

        dict_req = {
            "Device": device_name,
            "InstanceId": instance_id,
            "VolumeId": volume.id
        }

        return self.attach_volume_raw( volume.region, dict_req)

    def attach_volume_raw(self, region, dict_req):
        """
        Device='string',
        InstanceId='string',
        VolumeId='string',
        DryRun=True|False

        :return:
        """

        for response in self.execute(self.get_session_client(region=region).attach_volume, None, raw_data=True,
                                     filters_req=dict_req):
            return response

    def get_instance_password(self, instance, private_key_file_path):
        """
        Return instance autogenerated password.

        :param private_key_file_path:
        :param instance:
        :return:
        """

        # pylint: disable= import-outside-toplevel
        from Crypto.Cipher import PKCS1_v1_5
        # pylint: disable= import-outside-toplevel
        from Crypto.PublicKey import RSA

        with open(private_key_file_path, "r", encoding="utf-8") as key_file:
            key_text = key_file.read()
        key = RSA.importKey(key_text)
        cipher = PKCS1_v1_5.new(key)

        dict_req = {"InstanceId": instance.id}
        for response in self.execute(self.get_session_client(region=instance.region).get_password_data, "PasswordData",
                                     filters_req=dict_req):
            return cipher.decrypt(base64.b64decode(response), None).decode('utf8')

    def get_region_instance_types(self, region):
        """
        Standard.

        :param region:
        :return:
        """

        return list(self.yield_instance_types(region=region))

    def yield_instance_types(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all instance_types.

        :return:
        """

        regional_fetcher_generator = self.yield_instance_types_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            EC2InstanceType,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_instance_types_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_instance_types, "InstanceTypes", filters_req=filters_req
        )

    def yield_volumes(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all volumes.

        :return:
        """

        regional_fetcher_generator = self.yield_volumes_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            EC2Volume,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_volumes_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_volumes, "Volumes", filters_req=filters_req
        )

    def get_all_volumes(self, region=None, update_info=False, filters_req=None):
        """
        Get all ec2 volumes in current region.

        :return:
        """

        return list(self.yield_volumes(region=region, update_info=update_info, filters_req=filters_req))

    def get_region_volume_modifications(self, region, filters_req=None):
        """
        Standard

        @param region:
        @param filters_req:
        @return:
        """

        final_result = []

        for dict_src in self.execute(
                self.get_session_client(region=region).describe_volumes_modifications, "VolumesModifications",
                filters_req=filters_req
        ):
            final_result.append(EC2VolumeModification(dict_src))

        return final_result

    def modify_instance_attribute_raw(self, request, region=None):
        """
        modify_instance_attribute request.

        :return:
        """

        logger.info(f"Modifying instance: {request}")
        for response in self.execute(
                self.get_session_client(region=region).modify_instance_attribute, None, raw_data=True,
                filters_req=request
        ):
            self.clear_cache(EC2Instance)
            return response

    def start_instances(self, instances):
        """
        Start instances and wait.

        :param instances:
        :return:
        """

        instance_by_region = {}
        for ec2_instance in instances:
            try:
                instance_by_region[ec2_instance.region].append(ec2_instance)
            except KeyError:
                instance_by_region[ec2_instance.region] = [ec2_instance]

        for region, ec2_instances in instance_by_region.items():
            self.start_instances_raw(region, request={"InstanceIds": [ec2_instance.id for ec2_instance in ec2_instances]})

        for ec2_instance in instances:
            self.wait_for_status(
                ec2_instance,
                self.update_instance_information,
                [ec2_instance.State.RUNNING, ec2_instance.State.STOPPED],
                [ec2_instance.State.PENDING],
                [ec2_instance.State.SHUTTING_DOWN, ec2_instance.State.TERMINATED, ec2_instance.State.STOPPING],
            )

    def start_instances_raw(self, region, request):
        """
        modify_instance_attribute request.

        :return:
        """

        logger.info(f"Starting instances: {request}")
        for response in self.execute(
                self.get_session_client(region=region).start_instances, "StartingInstances", filters_req=request
        ):
            return response

    def create_tags_raw(self, request, region=None):
        """
        Creates or modifies tags.

        :return:
        """

        logger.info(f"Creating or modifying tags: {request}")
        for response in self.execute(
                self.get_session_client(region=region).create_tags, None, raw_data=True, filters_req=request
        ):
            return response

    def delete_tags_raw(self, request, region=None):
        """
        Deletes tags.

        :return:
        """

        logger.info(f"Deleting tags: {request}")
        for response in self.execute(
                self.get_session_client(region=region).delete_tags, None, raw_data=True, filters_req=request
        ):
            return response

    def yield_regions(self, update_info=False, filters_req=None):
        """
        Yield over all regions.

        :return:
        """

        regional_fetcher_generator = self.yield_regions_raw
        for obj in self.regional_service_entities_generator(regional_fetcher_generator,
                                                            Region,
                                                            update_info=update_info,
                                                            filters_req=filters_req,
                                                            global_service=True):
            try:
                delattr(obj, "region")
            except AttributeError:
                pass
            yield obj

    def yield_regions_raw(self, region, filters_req=None):
        """
        Yield dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_regions, "Regions", filters_req=filters_req
        )

    def dispose_amis(self, amis):
        """
        Standard

        :param amis:
        :return:
        """
        for ami in amis:
            request = {"ImageId": ami.id, "DryRun": False}
            logger.info(f"Deleting EC2 AMI Image: {request}")
            for _ in self.execute(
                    self.get_session_client(region=ami.region).deregister_image, None, raw_data=True,
                    filters_req=request
            ):
                pass
            self.clear_cache(AMI)

    def describe_instance_type_offerings_raw(self, region, instance_type):
        """
        Fetch availability zones by instance type.

        :return:
        """

        filters_req = {"Filters": [
            {
                "Name": "instance-type",
                "Values": [
                    instance_type
                ]
            }
        ],
            "LocationType": "availability-zone"
        }
        return list(self.execute(
            self.get_session_client(region=region).describe_instance_type_offerings, "InstanceTypeOfferings", filters_req=filters_req
        ))

    def yield_flow_logs(self, region=None, update_info=False, filters_req=None):
        """
        Yield over all VPC flow logs.

        :return:
        """

        regional_fetcher_generator = self.yield_flow_logs_raw
        yield from self.regional_service_entities_generator(regional_fetcher_generator,
                                                            VPCFlowLog,
                                                            update_info=update_info,
                                                            regions=[region] if region else None,
                                                            filters_req=filters_req)

    def yield_flow_logs_raw(self, region, filters_req=None):
        """
        Yield describe_flow_logs dictionaries.

        :return:
        """

        yield from self.execute(
            self.get_session_client(region=region).describe_flow_logs, "FlowLogs", filters_req=filters_req
        )

    def get_all_flow_logs(self, region=None, update_info=False, filters_req=None):
        """
        Standard

        :param region:
        :param update_info:
        :param filters_req:
        :return:
        """

        return list(self.yield_flow_logs(region=region, update_info=update_info, filters_req=filters_req))

    def get_region_flow_logs(self, region, update_info=False, filters_req=None):
        """
        Standard

        :param region:
        :param update_info:
        :param filters_req: e.g. {"Filters": [{"Name": "resource-id", "Values": ["vpc-horey"]}]}
        :return:
        """

        return list(self.yield_flow_logs(region=region, update_info=update_info, filters_req=filters_req))

    def update_flow_log_information(self, flow_log: VPCFlowLog):
        """
        Fetch the flow log by id, or, if id is not set, find the one with the same resource, traffic and destination.

        :param flow_log:
        :return: True if found.
        """

        if flow_log.id is not None:
            filters_req = {"FlowLogIds": [flow_log.id]}
        else:
            filters_req = {"Filters": [{"Name": "resource-id", "Values": [flow_log.resource_id]}]}

        for dict_src in self.yield_flow_logs_raw(flow_log.region, filters_req=filters_req):
            region_flow_log = VPCFlowLog(dict_src)
            if flow_log.id is not None or flow_log.is_same_configuration(region_flow_log):
                flow_log.update_from_raw_response(dict_src)
                return True

        return False

    def provision_flow_log(self, flow_log: VPCFlowLog):
        """
        Create the flow log unless one with the same resource, traffic and destination exists.

        :param flow_log:
        :return:
        """

        if self.update_flow_log_information(flow_log):
            return

        flow_log_ids = self.create_flow_logs_raw(flow_log.region, flow_log.generate_create_request())
        flow_log.id = flow_log_ids[0]
        if not self.update_flow_log_information(flow_log):
            raise RuntimeError(f"Created flow log {flow_log.id} was not found")

    def create_flow_logs_raw(self, region, request_dict):
        """
        create_flow_logs. AWS reports the resources it failed to create flow logs for in "Unsuccessful"
        instead of raising, they are raised here.

        :param region:
        :param request_dict:
        :return: created flow log ids.
        """

        logger.info(f"Creating VPC flow logs: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).create_flow_logs, None, raw_data=True, filters_req=request_dict
        ):
            self.clear_cache(VPCFlowLog)
            self.raise_on_unsuccessful_flow_logs("create_flow_logs", response)
            return response["FlowLogIds"]

        raise RuntimeError("create_flow_logs returned no response")

    def dispose_flow_logs(self, flow_logs):
        """
        Delete the flow logs, one request per region.

        :param flow_logs:
        :return:
        """

        flow_log_ids_by_region = {}
        for flow_log in flow_logs:
            flow_log_ids_by_region.setdefault(flow_log.region, []).extend(
                flow_log.generate_dispose_request()["FlowLogIds"])

        for region, flow_log_ids in flow_log_ids_by_region.items():
            self.delete_flow_logs_raw(region, {"FlowLogIds": flow_log_ids})

    def delete_flow_logs_raw(self, region, request_dict):
        """
        delete_flow_logs. AWS reports the flow logs it failed to delete in "Unsuccessful"
        instead of raising, they are raised here.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Deleting VPC flow logs: {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).delete_flow_logs, None, raw_data=True, filters_req=request_dict
        ):
            self.clear_cache(VPCFlowLog)
            self.raise_on_unsuccessful_flow_logs("delete_flow_logs", response)
            return response

        raise RuntimeError("delete_flow_logs returned no response")

    @staticmethod
    def raise_on_unsuccessful_flow_logs(operation_name, response):
        """
        Raise if the create/delete flow logs response has Unsuccessful items.

        :param operation_name:
        :param response:
        :return:
        """

        unsuccessful = response.get("Unsuccessful") or []
        if unsuccessful:
            errors = [f"{item.get('ResourceId')}: {item.get('Error', {}).get('Code')} "
                      f"{item.get('Error', {}).get('Message')}" for item in unsuccessful]
            raise RuntimeError(f"{operation_name} failed for: {errors}")

    # pylint: disable= too-many-arguments
    # pylint: disable= too-many-positional-arguments
    def get_flow_logs_integration_template(self, flow_log: VPCFlowLog, config_delivery_s3_destination_arn,
                                           integration_result_s3_destination_arn, partition_load_frequency="none",
                                           partition_start_date=None, partition_end_date=None):
        """
        Generate a CloudFormation template integrating an S3 destination flow log with Amazon Athena.

        :param flow_log:
        :param config_delivery_s3_destination_arn: S3 location the template is written to.
        :param integration_result_s3_destination_arn: S3 location of the Athena query results.
        :param partition_load_frequency: none | daily | weekly | monthly
        :param partition_start_date:
        :param partition_end_date:
        :return: presigned URL of the generated template.
        """

        request_dict = flow_log.generate_get_integration_template_request(
            config_delivery_s3_destination_arn, integration_result_s3_destination_arn,
            partition_load_frequency=partition_load_frequency, partition_start_date=partition_start_date,
            partition_end_date=partition_end_date)
        return self.get_flow_logs_integration_template_raw(flow_log.region, request_dict)

    def get_flow_logs_integration_template_raw(self, region, request_dict):
        """
        get_flow_logs_integration_template.

        :param region:
        :param request_dict:
        :return: presigned URL of the generated template.
        """

        for response in self.execute(
                self.get_session_client(region=region).get_flow_logs_integration_template, "Result",
                filters_req=request_dict
        ):
            return response

        raise RuntimeError("get_flow_logs_integration_template returned no response")

    def yield_describe_network_interfaces_raw(self, region, filters_req=None):
        """
        DescribeNetworkInterfaces "NetworkInterfaces" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeNetworkInterfaces request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).describe_network_interfaces, "NetworkInterfaces",
            filters_req=filters_req)

    def yield_describe_security_groups_raw(self, region, filters_req=None):
        """
        DescribeSecurityGroups "SecurityGroups" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeSecurityGroups request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).describe_security_groups, "SecurityGroups",
            filters_req=filters_req)

    def yield_describe_subnets_raw(self, region, filters_req=None):
        """
        DescribeSubnets "Subnets" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeSubnets request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_subnets, "Subnets",
                                        filters_req=filters_req)

    def yield_describe_route_tables_raw(self, region, filters_req=None):
        """
        DescribeRouteTables "RouteTables" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeRouteTables request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_route_tables, "RouteTables",
                                        filters_req=filters_req)

    def yield_describe_network_acls_raw(self, region, filters_req=None):
        """
        DescribeNetworkAcls "NetworkAcls" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeNetworkAcls request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_network_acls, "NetworkAcls",
                                        filters_req=filters_req)

    def yield_describe_vpcs_raw(self, region, filters_req=None):
        """
        DescribeVpcs "Vpcs" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeVpcs request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_vpcs, "Vpcs",
                                        filters_req=filters_req)

    def yield_describe_nat_gateways_raw(self, region, filters_req=None):
        """
        DescribeNatGateways "NatGateways" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeNatGateways request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_nat_gateways, "NatGateways",
                                        filters_req=filters_req)

    def yield_describe_vpc_endpoints_raw(self, region, filters_req=None):
        """
        DescribeVpcEndpoints "VpcEndpoints" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeVpcEndpoints request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_vpc_endpoints, "VpcEndpoints",
                                        filters_req=filters_req)

    def yield_describe_network_insights_analyses_raw(self, region, filters_req=None):
        """
        DescribeNetworkInsightsAnalyses "NetworkInsightsAnalyses" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeNetworkInsightsAnalyses request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).describe_network_insights_analyses, "NetworkInsightsAnalyses",
            filters_req=filters_req)

    def yield_describe_network_insights_paths_raw(self, region, filters_req=None):
        """
        DescribeNetworkInsightsPaths "NetworkInsightsPaths" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeNetworkInsightsPaths request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).describe_network_insights_paths, "NetworkInsightsPaths",
            filters_req=filters_req)

    def yield_describe_instance_status_raw(self, region, filters_req=None):
        """
        DescribeInstanceStatus "InstanceStatuses" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeInstanceStatus request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).describe_instance_status, "InstanceStatuses",
            filters_req=filters_req)

    def get_console_output_raw(self, region, filters_req=None):
        """
        GetConsoleOutput response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetConsoleOutput request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_console_output, filters_req=filters_req)

    def yield_describe_volumes_raw(self, region, filters_req=None):
        """
        DescribeVolumes "Volumes" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeVolumes request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_volumes, "Volumes",
                                        filters_req=filters_req)

    def yield_describe_snapshots_raw(self, region, filters_req=None):
        """
        DescribeSnapshots "Snapshots" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeSnapshots request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_snapshots, "Snapshots",
                                        filters_req=filters_req)

    def yield_describe_regions_raw(self, region, filters_req=None):
        """
        DescribeRegions "Regions" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the DescribeRegions request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).describe_regions, "Regions",
                                        filters_req=filters_req)
