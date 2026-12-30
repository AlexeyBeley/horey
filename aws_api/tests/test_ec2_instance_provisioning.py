"""
Unit tests (no AWS access) of EC2 instance provisioning:
EC2Client.provision_ec2_instance existing-instance detection and EC2Instance.generate_create_request.

"""

from unittest.mock import Mock

import pytest

from horey.aws_api.aws_clients.ec2_client import EC2Client
from horey.aws_api.aws_services_entities.ec2_instance import EC2Instance

# pylint: disable= missing-function-docstring

NAME = "server-horey"


def make_desired_instance():
    ec2_instance = EC2Instance({})
    ec2_instance.region = "us-east-1"
    ec2_instance.image_id = "ami-horey"
    ec2_instance.instance_type = "t3a.medium"
    ec2_instance.key_name = "key-horey"
    ec2_instance.min_count = 1
    ec2_instance.max_count = 1
    ec2_instance.tags = [{"Key": "Name", "Value": NAME}]
    return ec2_instance


def make_existing_instance(instance_id, state, name=NAME):
    return EC2Instance({"InstanceId": instance_id, "State": {"Name": state},
                        "Tags": [{"Key": "Name", "Value": name}],
                        "Placement": {"AvailabilityZone": "us-east-1a"}})


def make_client(existing_instances):
    client = EC2Client.__new__(EC2Client)
    client.get_region_ec2_instances = Mock(return_value=existing_instances)
    client.provision_ec2_instance_raw = Mock(return_value={
        "InstanceId": "i-horey-new", "State": {"Name": "pending"},
        "Tags": [{"Key": "Name", "Value": NAME}]})
    client.wait_for_status = Mock()
    return client


@pytest.mark.parametrize("state", ["stopped", "stopping", "running", "pending"])
def test_provision_ec2_instance_reuses_existing(state):
    client = make_client([make_existing_instance("i-horey", state)])
    ec2_instance = make_desired_instance()
    client.provision_ec2_instance(ec2_instance, wait_until_active=True)
    client.provision_ec2_instance_raw.assert_not_called()
    client.wait_for_status.assert_not_called()
    assert ec2_instance.id == "i-horey"
    assert ec2_instance.state == {"Name": state}


def test_provision_ec2_instance_filters_by_name_and_state():
    client = make_client([])
    client.provision_ec2_instance(make_desired_instance())
    filters = client.get_region_ec2_instances.call_args.kwargs["custom_filters"]["Filters"]
    assert {"Name": "tag:Name", "Values": [NAME]} in filters
    assert {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]} in filters


def test_provision_ec2_instance_reuse_stopped_false_creates():
    client = make_client([make_existing_instance("i-horey", "stopped")])
    ec2_instance = make_desired_instance()
    client.provision_ec2_instance(ec2_instance, reuse_stopped=False)
    client.provision_ec2_instance_raw.assert_called_once()
    assert ec2_instance.id == "i-horey-new"
    filters = client.get_region_ec2_instances.call_args.kwargs["custom_filters"]["Filters"]
    assert {"Name": "instance-state-name", "Values": ["pending", "running"]} in filters


@pytest.mark.parametrize("state", ["terminated", "shutting-down"])
def test_provision_ec2_instance_dead_instances_ignored(state):
    client = make_client([make_existing_instance("i-horey", state)])
    ec2_instance = make_desired_instance()
    client.provision_ec2_instance(ec2_instance)
    client.provision_ec2_instance_raw.assert_called_once()
    assert ec2_instance.id == "i-horey-new"


def test_provision_ec2_instance_multiple_matches_raise():
    client = make_client([make_existing_instance("i-horey-1", "running"),
                          make_existing_instance("i-horey-2", "stopped")])
    with pytest.raises(RuntimeError, match="i-horey-1.*i-horey-2"):
        client.provision_ec2_instance(make_desired_instance())
    client.provision_ec2_instance_raw.assert_not_called()


def test_provision_ec2_instance_non_matching_name_skipped():
    client = make_client([make_existing_instance("i-horey-other", "running", name=f"{NAME}-other")])
    ec2_instance = make_desired_instance()
    client.provision_ec2_instance(ec2_instance)
    client.provision_ec2_instance_raw.assert_called_once()
    assert ec2_instance.id == "i-horey-new"


def test_generate_create_request_defaults_unchanged():
    request = make_desired_instance().generate_create_request()
    assert "DisableApiTermination" not in request
    assert "MetadataOptions" not in request


def test_generate_create_request_protection_and_metadata_options():
    ec2_instance = make_desired_instance()
    ec2_instance.disable_api_termination = True
    ec2_instance.metadata_options = {"HttpTokens": "required", "HttpEndpoint": "enabled"}
    request = ec2_instance.generate_create_request()
    assert request["DisableApiTermination"] is True
    assert request["MetadataOptions"] == {"HttpTokens": "required", "HttpEndpoint": "enabled"}
