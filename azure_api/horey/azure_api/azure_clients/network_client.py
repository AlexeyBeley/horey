"""
Azure API CLient
"""

from azure.mgmt.network import NetworkManagementClient
from azure.mgmt.network.models import NextHopParameters, VerificationIPFlowParameters
from horey.azure_api.azure_clients.azure_client import AzureClient
from horey.azure_api.azure_service_entities.load_balancer import LoadBalancer
from horey.azure_api.azure_service_entities.nat_gateway import NatGateway
from horey.azure_api.azure_service_entities.network_interface import NetworkInterface
from horey.azure_api.azure_service_entities.public_ip_address import PublicIpAddress
from horey.azure_api.azure_service_entities.network_security_group import (
    NetworkSecurityGroup,
)
from horey.azure_api.azure_service_entities.virtual_network import VirtualNetwork
from horey.azure_api.azure_service_entities.route_table import RouteTable

from horey.h_logger import get_logger

logger = get_logger()


class NetworkClient(AzureClient):
    """
    Main class
    """

    CLIENT_CLASS = NetworkManagementClient

    def raw_create_virtual_networks(self, lst_args):
        """
        RESOURCE_GROUP_NAME,
        VNET_NAME,
        {
            "location": LOCATION,
            "address_space": {
                "address_prefixes": ["10.0.0.0/16"]
            }
        }
        """
        response = self.client.virtual_networks.begin_create_or_update(*lst_args)
        return response

    def raw_create_subnet(self, lst_args):
        """
        RESOURCE_GROUP_NAME,
        VNET_NAME, SUBNET_NAME,
        { "address_prefix": "10.0.0.0/24" }
        """
        logger.info(f"Begin subnet creation: '{lst_args[0]} {lst_args[1]}'")
        # pylint: disable = no-member
        response = self.client.subnet.begin_create_or_update(*lst_args)
        return response

    def provision_public_ip_addresses(self, public_ip_address):
        """
        Standard.

        :param public_ip_address:
        :return:
        """

        response = self.raw_create_public_ip_addresses(
            public_ip_address.generate_create_request()
        )
        public_ip_address.update_after_creation(response)

    def raw_create_public_ip_addresses(self, lst_args):
        """
        Update/create ip address

        :param lst_args:
        :return:
        """
        logger.info(f"Public ip address create/update: '{lst_args[0]} {lst_args[1]}'")
        response = self.client.public_ip_addresses.begin_create_or_update(*lst_args)
        response.wait()
        return response.result()

    def dispose_public_ip_addresses(self, public_ip, asynchronous=False):
        """
        resource_group_name: str, public_ip_address_name

        :param public_ip:
        :param asynchronous:
        :return:
        """

        logger.info(f"Begin public ip address deletion: '{public_ip.resource_group_name} {public_ip.name}'")
        response = self.client.public_ip_addresses.begin_delete(public_ip.resource_group_name, public_ip.name)
        if not asynchronous:
            response.wait()
        return response

    def provision_network_interface(self, network_interface: NetworkInterface):
        """
        Standard.

        :param network_interface:
        :return:
        """

        request = network_interface.generate_create_request()
        response = self.raw_create_network_interfaces(request)
        network_interface.update_after_creation(response)

    def raw_create_network_interfaces(self, lst_args):
        """
        Standard.

        :param lst_args:
        :return:
        """

        logger.info(f"Network interface create/update: '{lst_args[0]} {lst_args[1]}'")
        response = self.client.network_interfaces.begin_create_or_update(*lst_args)
        response.wait()
        return response.result()

    def raw_create_nat_gateway(self, lst_args):
        """
        Standard.

        :param lst_args:
        :return:
        """
        logger.info(f"Begin nat gateway creation: '{lst_args[0]} {lst_args[1]}'")
        response = self.client.nat_gateways.begin_create_or_update(*lst_args)
        return response.result()

    def raw_create_load_balancer(self, lst_args):
        """
        Standard.

        :param lst_args:
        :return:
        """
        logger.info(f"Begin load balancer creation: '{lst_args[0]} {lst_args[1]}'")
        response = self.client.load_balancers.begin_create_or_update(*lst_args)
        response.wait()
        return response.result()

    def raw_delete_load_balancer(self, obj_repr):
        """
        Standard.

        :param obj_repr:
        :return:
        """

        logger.info(
            f"Begin load balancer deletion: '{obj_repr.resource_group_name} {obj_repr.name}'"
        )
        response = self.client.load_balancers.begin_delete(
            obj_repr.resource_group_name, obj_repr.name
        )
        response.wait()
        return response.status() == "Succeeded"

    def dispose_network_interface(self, obj_repr, asynchronous=False):
        """
        Delete interfaces.

        :param obj_repr:
        :param asynchronous:
        :return:
        """
        logger.info(
            f"Begin network interface deletion: '{obj_repr.resource_group_name} {obj_repr.name}'"
        )
        response = self.client.network_interfaces.begin_delete(
            obj_repr.resource_group_name, obj_repr.name
        )
        if not asynchronous:
            response.wait()
        return response

    def raw_create_network_security_group(self, lst_args):
        """
        #nsg = network_client.network_security_groups.begin_create_or_update(resource_group_name, "testnsg", parameters=nsg_params)
        """
        logger.info(
            f"Begin network security group creation: '{lst_args[0]} {lst_args[1]}'"
        )
        response = self.client.network_security_groups.begin_create_or_update(*lst_args)
        response.wait()
        return response.result()

    def get_all_load_balancers(self, resource_group):
        """
        Standard

        :param resource_group:
        :return:
        """

        return [
            LoadBalancer(obj.as_dict())
            for obj in self.client.load_balancers.list(resource_group.name)
        ]

    def get_all_nat_gateways(self, resource_group, resource_group_name=None):
        """
        Standard

        :param resource_group:
        :param resource_group_name:
        :return:
        """

        if resource_group_name is None:
            resource_group_name = resource_group.name

        return [
            NatGateway(obj.as_dict())
            for obj in self.client.nat_gateways.list(resource_group_name)
        ]

    def get_all_network_interfaces(self, resource_group, resource_group_name=None):
        """
        Standard

        :param resource_group:
        :param resource_group_name:
        :return:
        """

        if resource_group_name is None:
            resource_group_name = resource_group.name

        return [
            NetworkInterface(obj.as_dict())
            for obj in self.client.network_interfaces.list(resource_group_name)
        ]

    def get_all_public_ip_addresses(self, resource_group, resource_group_name=None):
        """
        Standard

        :param resource_group_name:
        :param resource_group:
        :return:
        """

        resource_group_name = resource_group_name or resource_group.name

        return [
            PublicIpAddress(obj.as_dict())
            for obj in self.client.public_ip_addresses.list(resource_group_name)
        ]

    def get_all_network_security_groups(self, network_resource_group):
        """
        Standard

        :param network_resource_group:
        :return:
        """

        return [
            NetworkSecurityGroup(obj.as_dict())
            for obj in self.client.network_security_groups.list(
                network_resource_group.name
            )
        ]

    def get_all_virtual_networks(self, resource_group):
        """
        Standard

        :param resource_group:
        :return:
        """
        return [
            VirtualNetwork(obj.as_dict())
            for obj in self.client.virtual_networks.list(resource_group.name)
        ]

    def get_all_route_tables(self, resource_group_name=None):
        """
        Get route tables
        :param resource_group_name:
        :return:
        """

        if resource_group_name:
            route_tables = self.client.route_tables.list(resource_group_name)
        else:
            route_tables = self.client.route_tables.list_all()

        return [
            RouteTable(obj.as_dict())
            for obj in route_tables
        ]

    def provision_route_table(self, route_table: RouteTable):
        """
        Provision route table
        :param route_table:
        :return:
        """

        response = self.client.route_tables.begin_create_or_update(
            *route_table.generate_create_request()
        )
        response.wait()
        ret =  response.result()
        return route_table.update_from_raw_response(ret.as_dict())


    # Operations group name -> its subscription wide list method name.
    LIST_ALL_METHOD_NAMES = {
        "network_interfaces": "list_all",
        "network_security_groups": "list_all",
        "route_tables": "list_all",
        "virtual_networks": "list_all",
        "load_balancers": "list_all",
        "application_gateways": "list_all",
        "nat_gateways": "list_all",
        "public_ip_addresses": "list_all",
        "private_endpoints": "list_by_subscription",
    }

    def get_all_raw(self, operations_name, resource_group_name=None):
        """
        List resources as dicts. No resource group - the whole subscription.

        :param operations_name: network client operations group, e.g. "network_interfaces", see LIST_ALL_METHOD_NAMES.
        :param resource_group_name:
        :return: list of dicts.
        """

        if operations_name not in self.LIST_ALL_METHOD_NAMES:
            raise ValueError(f"Unsupported operations group: {operations_name}")
        operations = getattr(self.client, operations_name)
        if resource_group_name:
            objects = operations.list(resource_group_name)
        else:
            objects = getattr(operations, self.LIST_ALL_METHOD_NAMES[operations_name])()
        return [obj.as_dict() for obj in objects]

    def get_raw(self, operations_name, resource_group_name, name):
        """
        Get a resource as dict.

        :param operations_name: see get_all_raw.
        :param resource_group_name:
        :param name:
        :return: dict
        """

        if operations_name not in self.LIST_ALL_METHOD_NAMES:
            raise ValueError(f"Unsupported operations group: {operations_name}")
        return getattr(self.client, operations_name).get(resource_group_name, name).as_dict()

    def get_effective_route_table(self, resource_group_name, network_interface_name):
        """
        Routes in effect on a NIC: system routes, UDRs and BGP. Azure runs it as a short POST job, it changes nothing.
        The NIC must be attached to a running VM.

        :param resource_group_name:
        :param network_interface_name:
        :return: list of route dicts.
        """

        poller = self.client.network_interfaces.begin_get_effective_route_table(resource_group_name,
                                                                                 network_interface_name)
        return poller.result().as_dict().get("value", [])

    def get_effective_network_security_groups(self, resource_group_name, network_interface_name):
        """
        NSG rules in effect on a NIC: the NIC and subnet NSGs combined, expanded prefixes.
        Azure runs it as a short POST job, it changes nothing. The NIC must be attached to a running VM.

        :param resource_group_name:
        :param network_interface_name:
        :return: list of dicts, one per associated NSG.
        """

        poller = self.client.network_interfaces.begin_list_effective_network_security_groups(resource_group_name,
                                                                                              network_interface_name)
        return poller.result().as_dict().get("value", [])

    def get_network_watcher(self, location):
        """
        The region's network watcher, usually NetworkWatcher_<location> in NetworkWatcherRG.

        :param location:
        :return: dict
        """

        location = location.replace(" ", "").lower()
        for watcher in self.client.network_watchers.list_all():
            if (watcher.location or "").replace(" ", "").lower() == location:
                return watcher.as_dict()
        raise ValueError(f"No network watcher in {location}")

    @staticmethod
    def split_resource_id(resource_id):
        """
        Resource group and name of a resource id.

        :param resource_id:
        :return: (resource group name, name)
        """

        parts = resource_id.split("/")
        return parts[parts.index("resourceGroups") + 1], parts[-1]

    def verify_ip_flow(self, location, vm_id, direction, protocol, local_ip_address, local_port,
                       remote_ip_address, remote_port, network_interface_id=None):
        """
        Would a packet be allowed to/from a VM, and by which NSG rule. Network Watcher POST job, changes nothing.

        :param location: the VM region.
        :param vm_id:
        :param direction: Inbound / Outbound
        :param protocol: TCP / UDP
        :param local_ip_address: the VM IP.
        :param local_port:
        :param remote_ip_address:
        :param remote_port:
        :param network_interface_id: needed when the VM has several NICs.
        :return: {"access": "Allow"/"Deny", "rule_name": ...}
        """

        watcher = self.get_network_watcher(location)
        parameters = VerificationIPFlowParameters(
            target_resource_id=vm_id, direction=direction, protocol=protocol, local_port=str(local_port),
            remote_port=str(remote_port), local_ip_address=local_ip_address, remote_ip_address=remote_ip_address,
            target_nic_resource_id=network_interface_id)
        resource_group_name, name = self.split_resource_id(watcher["id"])
        return self.client.network_watchers.begin_verify_ip_flow(resource_group_name, name,
                                                                 parameters).result().as_dict()

    def get_next_hop(self, location, vm_id, source_ip_address, destination_ip_address, network_interface_id=None):
        """
        Next hop of a packet from a VM. Network Watcher POST job, changes nothing.

        :param location: the VM region.
        :param vm_id:
        :param source_ip_address: the VM IP.
        :param destination_ip_address:
        :param network_interface_id: needed when the VM has several NICs.
        :return: {"next_hop_type": ..., "next_hop_ip_address": ..., "route_table_id": ...}
        """

        watcher = self.get_network_watcher(location)
        parameters = NextHopParameters(target_resource_id=vm_id, source_ip_address=source_ip_address,
                                       destination_ip_address=destination_ip_address,
                                       target_nic_resource_id=network_interface_id)
        resource_group_name, name = self.split_resource_id(watcher["id"])
        return self.client.network_watchers.begin_get_next_hop(resource_group_name, name,
                                                               parameters).result().as_dict()

    def get_application_gateway_backend_health(self, resource_group_name, name):
        """
        Application gateway backend pools health: per server the probe health and log.
        Azure runs it as a POST job, it changes nothing.

        :param resource_group_name:
        :param name:
        :return: dict
        """

        return self.client.application_gateways.begin_backend_health(resource_group_name, name).result().as_dict()

    def get_all_flow_logs(self):
        """
        Flow logs configured in all the network watchers of the subscription.

        :return: list of dicts.
        """

        ret = []
        for watcher in self.client.network_watchers.list_all():
            resource_group_name, name = self.split_resource_id(watcher.id)
            ret += [flow_log.as_dict() for flow_log in self.client.flow_logs.list(resource_group_name, name)]
        return ret
