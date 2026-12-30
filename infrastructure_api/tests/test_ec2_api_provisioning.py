"""
Unit tests (no AWS access) of EC2API instance and Elastic IP provisioning and the EC2 MCP tools using them.

"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.ec2_api import EC2API
from horey.infrastructure_api.mcp_tools.ec2_api_mcp_tools import EC2APIMCPTools

# pylint: disable= missing-function-docstring, redefined-outer-name

INSTANCE_TYPE = "t3a.medium"


def make_subnet(subnet_id, zone):
    return SimpleNamespace(id=subnet_id, availability_zone=zone)


@pytest.fixture
def environment_api():
    aws_api = Mock()
    aws_api.ec2_client.describe_instance_type_offerings_raw.return_value = [{"Location": "us-east-1a"},
                                                                           {"Location": "us-east-1b"}]
    environment = SimpleNamespace(
        region=Region.get_region("us-east-1"),
        configuration=SimpleNamespace(tags=[{"Key": "env", "Value": "env-horey"},
                                            {"Key": "Name", "Value": "env-name-horey"}]),
        private_subnets=[make_subnet("subnet-horey-private-c", "us-east-1c"),
                         make_subnet("subnet-horey-private-a", "us-east-1a")],
        public_subnets=[make_subnet("subnet-horey-public-c", "us-east-1c"),
                        make_subnet("subnet-horey-public-b", "us-east-1b")],
        aws_api=aws_api)
    return environment


@pytest.fixture
def ec2_api(environment_api):
    api = EC2API(Mock(), environment_api)
    api.get_ubuntu24_04_image = Mock(return_value=SimpleNamespace(id="ami-horey"))
    return api


def provision(ec2_api, **kwargs):
    ec2_api.provision_ubuntu_24_04_instance("server-horey", security_groups=[SimpleNamespace(id="sg-horey")],
                                            key_name="key-horey", **kwargs)
    ec2_instance = ec2_api.environment_api.aws_api.provision_ec2_instance.call_args.args[0]
    return ec2_instance, ec2_instance.generate_create_request()


def test_provision_ubuntu_defaults_unchanged(ec2_api):
    ec2_instance, request = provision(ec2_api)
    interface = request["NetworkInterfaces"][0]
    assert interface["AssociatePublicIpAddress"] is False
    assert interface["SubnetId"] == "subnet-horey-private-a"
    assert "Encrypted" not in request["BlockDeviceMappings"][0]["Ebs"]
    assert "DisableApiTermination" not in request
    assert "MetadataOptions" not in request
    assert ec2_instance.get_tagname() == "server-horey"
    ec2_api.environment_api.aws_api.provision_ec2_instance.assert_called_once_with(ec2_instance,
                                                                                   wait_until_active=True)


def test_provision_ubuntu_public_with_options(ec2_api):
    _, request = provision(ec2_api, subnet_type="public", volume_encrypted=True, disable_api_termination=True,
                           imdsv2_required=True, associate_public_ip_address=True)
    assert request["NetworkInterfaces"][0]["SubnetId"] == "subnet-horey-public-b"
    assert request["NetworkInterfaces"][0]["AssociatePublicIpAddress"] is True
    assert request["BlockDeviceMappings"][0]["Ebs"]["Encrypted"] is True
    assert request["DisableApiTermination"] is True
    assert request["MetadataOptions"] == {"HttpTokens": "required", "HttpEndpoint": "enabled"}


def test_provision_ubuntu_bogus_subnet_type(ec2_api):
    with pytest.raises(ValueError, match="subnet_type"):
        provision(ec2_api, subnet_type="bogus")


def test_provision_ubuntu_explicit_subnet(ec2_api):
    _, request = provision(ec2_api, subnet_type="public", subnet_id="subnet-horey-public-b")
    assert request["NetworkInterfaces"][0]["SubnetId"] == "subnet-horey-public-b"


def test_provision_ubuntu_explicit_subnet_not_in_list(ec2_api):
    with pytest.raises(ValueError, match="subnet-horey-private-a"):
        provision(ec2_api, subnet_type="public", subnet_id="subnet-horey-private-a")


def test_provision_ubuntu_explicit_subnet_zone_without_offering(ec2_api):
    with pytest.raises(RuntimeError, match=INSTANCE_TYPE):
        provision(ec2_api, subnet_type="public", subnet_id="subnet-horey-public-c", instance_type=INSTANCE_TYPE)


def test_provision_ubuntu_no_subnet_offering(ec2_api):
    ec2_api.environment_api.aws_api.ec2_client.describe_instance_type_offerings_raw.return_value = []
    with pytest.raises(RuntimeError, match="No environment private subnets"):
        provision(ec2_api)


def mock_elastic_address_provisioning(ec2_api, dict_src, associated_dict_src=None):
    aws_api = ec2_api.environment_api.aws_api
    aws_api.provision_elastic_address.side_effect = \
        lambda elastic_address: elastic_address.update_from_raw_response(dict_src)
    if associated_dict_src is not None:
        aws_api.ec2_client.get_region_elastic_addresses.return_value = [SimpleNamespace(dict_src=associated_dict_src)]
    return aws_api


EIP = {"AllocationId": "eipalloc-horey", "PublicIp": "192.0.2.10"}
EIP_ASSOCIATED = dict(EIP, InstanceId="i-horey", AssociationId="eipassoc-horey", NetworkInterfaceId="eni-horey")


def test_provision_elastic_address_allocates_and_associates(ec2_api):
    aws_api = mock_elastic_address_provisioning(ec2_api, EIP, EIP_ASSOCIATED)
    ec2_instance = SimpleNamespace(id="i-horey")
    elastic_address = ec2_api.provision_elastic_address("eip-horey", ec2_instance=ec2_instance)

    provisioned = aws_api.provision_elastic_address.call_args.args[0]
    assert {"Key": "Name", "Value": "eip-horey"} in provisioned.tags
    assert {"Key": "env", "Value": "env-horey"} in provisioned.tags
    assert {"Key": "Name", "Value": "env-name-horey"} not in provisioned.tags
    aws_api.associate_elastic_address.assert_called_once_with(ec2_instance, elastic_address)
    assert aws_api.ec2_client.get_region_elastic_addresses.call_args.kwargs["filters_req"] == \
           {"AllocationIds": ["eipalloc-horey"]}
    assert elastic_address.instance_id == "i-horey"
    assert elastic_address.association_id == "eipassoc-horey"


def test_provision_elastic_address_without_instance(ec2_api):
    aws_api = mock_elastic_address_provisioning(ec2_api, EIP)
    elastic_address = ec2_api.provision_elastic_address("eip-horey")
    aws_api.associate_elastic_address.assert_not_called()
    assert elastic_address.id == "eipalloc-horey"


def test_provision_elastic_address_already_associated(ec2_api):
    aws_api = mock_elastic_address_provisioning(ec2_api, EIP_ASSOCIATED)
    ec2_api.provision_elastic_address("eip-horey", ec2_instance=SimpleNamespace(id="i-horey"))
    aws_api.associate_elastic_address.assert_not_called()


def test_provision_elastic_address_associated_elsewhere(ec2_api):
    aws_api = mock_elastic_address_provisioning(ec2_api, EIP_ASSOCIATED)
    with pytest.raises(RuntimeError, match="i-horey.*eni-horey.*i-horey-other"):
        ec2_api.provision_elastic_address("eip-horey", ec2_instance=SimpleNamespace(id="i-horey-other"))
    aws_api.associate_elastic_address.assert_not_called()


class FakeRegistry:
    """
    Collects the registered tool functions by name.
    """

    def __init__(self):
        self.tools = {}
        self.annotations = {}

    def tool(self, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            self.annotations[func.__name__] = kwargs
            return func
        return decorator


@pytest.fixture
def mcp_tools():
    registry = FakeRegistry()
    tools = EC2APIMCPTools(registry, Mock())
    tools.ec2_api = Mock()
    tools.register()
    return registry, tools.ec2_api.return_value


def test_mcp_provision_ubuntu_passes_options(mcp_tools):
    registry, api = mcp_tools
    api.provision_ubuntu_24_04_instance.return_value = Mock(security_groups=[], placement={}, state={})
    registry.tools["ec2_provision_ubuntu_24_04_instance"]("server-horey", ["sg-name-horey"], subnet_type="public",
                                                          volume_encrypted=True, disable_api_termination=True,
                                                          imdsv2_required=True)
    kwargs = api.provision_ubuntu_24_04_instance.call_args.kwargs
    assert kwargs["subnet_type"] == "public"
    assert kwargs["volume_encrypted"] is True
    assert kwargs["disable_api_termination"] is True
    assert kwargs["imdsv2_required"] is True
    assert "associate_public_ip_address" not in kwargs


def test_mcp_provision_elastic_address(mcp_tools):
    registry, api = mcp_tools
    api.provision_elastic_address.return_value = SimpleNamespace(id="eipalloc-horey", public_ip="192.0.2.10",
                                                                 instance_id="i-horey",
                                                                 association_id="eipassoc-horey")
    result = registry.tools["ec2_provision_elastic_address"]("eip-horey", instance_name="server-horey")
    api.get_instance.assert_called_once_with(name="server-horey")
    api.provision_elastic_address.assert_called_once_with("eip-horey", ec2_instance=api.get_instance.return_value)
    assert result == {"name": "eip-horey", "allocation_id": "eipalloc-horey", "public_ip": "192.0.2.10",
                      "instance_id": "i-horey", "association_id": "eipassoc-horey"}
    assert registry.annotations["ec2_provision_elastic_address"] == {"idempotent": True}


def test_mcp_provision_elastic_address_without_instance(mcp_tools):
    registry, api = mcp_tools
    api.provision_elastic_address.return_value = SimpleNamespace(id="eipalloc-horey", public_ip="192.0.2.10",
                                                                 instance_id=None, association_id=None)
    registry.tools["ec2_provision_elastic_address"]("eip-horey")
    api.get_instance.assert_not_called()
    api.provision_elastic_address.assert_called_once_with("eip-horey", ec2_instance=None)
