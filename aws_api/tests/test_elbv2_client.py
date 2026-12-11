"""
ELB V2 client tests.

"""
import os
from unittest.mock import MagicMock, patch

import pytest

from horey.aws_api.aws_clients.elbv2_client import ELBV2Client
from horey.aws_api.aws_services_entities.elbv2_load_balancer import LoadBalancer
from horey.aws_api.aws_services_entities.elbv2_target_group import ELBV2TargetGroup

from horey.aws_api.base_entities.aws_account import AWSAccount
from horey.aws_api.base_entities.region import Region
from horey.common_utils.common_utils import CommonUtils


ELBV2Client().main_cache_dir_path = os.path.abspath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "..", "..",
            "ignore",
            "cache"
        )
    )

client = ELBV2Client()

# pylint: disable= missing-function-docstring

@pytest.mark.done
def test_clear_cache():
    client.clear_cache(ELBV2TargetGroup)
    client.clear_cache(LoadBalancer)

def test_init_client():
    assert isinstance(ELBV2Client(), ELBV2Client)


def provision_load_balancer():
    load_balancer = LoadBalancer({})
    load_balancer.region = Region.get_region("us-west-2")

    load_balancer.name = "lb-test"
    load_balancer.subnets = mock_values["load_balancer_test_provision_subnets"]
    load_balancer.scheme = "internet-facing"

    load_balancer.tags = [{
        "Key": "Name",
        "Value": load_balancer.name
    }]
    load_balancer.type = "application"
    load_balancer.ip_address_type = "ipv4"

    client.provision_load_balancer(load_balancer)
    return load_balancer

@pytest.mark.todo
def test_provision_load_balancer():
    load_balancer = provision_load_balancer()

    assert load_balancer.arn is not None

@pytest.mark.todo
def test_dispose_load_balancer():
    load_balancer = LoadBalancer({})
    load_balancer.region = Region.get_region("us-west-2")

    load_balancer.name = "lb-test"
    client.dispose_load_balancer(load_balancer)

@pytest.mark.todo
def test_provision_listener():
    load_balancer = provision_load_balancer()
    listener = LoadBalancer.Listener({})
    listener.protocol = "HTTPS"
    listener.ssl_policy = "ELBSecurityPolicy-FS-1-2-2019-08"

    listener.port = 443
    listener.certificates = [
        {
            "CertificateArn": mock_values["cert_1_arn"]
        }]

    listener.default_actions = [
        {
            "Type": "redirect",
            "Order": 1,
            "RedirectConfig": {
                "Protocol": "HTTPS",
                "Port": "444",
                "Host": "#{host}",
                "Path": "/#{path}",
                "Query": "#{query}",
                "StatusCode": "HTTP_301"
            }
        }
    ]

    listener.load_balancer_arn = load_balancer.arn
    listener.region = load_balancer.region

    client.provision_load_balancer_listener(listener)
    client.dispose_listener_raw(listener.generate_dispose_request())

@pytest.mark.todo
def test_provision_listener_multiple_certs():
    load_balancer = provision_load_balancer()
    listener = LoadBalancer.Listener({})
    listener.protocol = "HTTPS"
    listener.ssl_policy = "ELBSecurityPolicy-FS-1-2-2019-08"

    listener.port = 443
    listener.certificates = [
        {
            "CertificateArn": mock_values["cert_1_arn"]
        },
        {
            "CertificateArn": mock_values["cert_2_arn"]
        }
    ]

    listener.default_actions = [
        {
            "Type": "redirect",
            "Order": 1,
            "RedirectConfig": {
                "Protocol": "HTTPS",
                "Port": "444",
                "Host": "#{host}",
                "Path": "/#{path}",
                "Query": "#{query}",
                "StatusCode": "HTTP_301"
            }
        }
    ]

    listener.load_balancer_arn = load_balancer.arn
    listener.region = load_balancer.region

    client.provision_load_balancer_listener(listener)
    client.dispose_listener_raw(listener.generate_dispose_request())

@pytest.mark.todo
def test_set_rule_priorities_raw():
    """

    {"RuleArn": "", "Priority": 1},

    :return:
    """

    request = {"RulePriorities": [
        {"RuleArn": "arn", "Priority": 2},
    ]}

    AWSAccount.set_aws_region(Region.get_region("us-west-2"))
    ret = client.set_rule_priorities_raw(request)
    print(ret)

@pytest.mark.done
def test_get_all_target_groups_not_full_information():
    response = client.get_all_target_groups(full_information=False)
    assert len(response) > 1

@pytest.mark.done
def test_get_all_target_groups_full_information():
    response = client.get_all_target_groups(full_information=True)
    assert len(response) > 1

@pytest.mark.done
def test_yield_target_groups():
    obj = None
    for obj in client.yield_target_groups():
        break
    assert obj.arn is not None

# pylint: disable= missing-function-docstring

@pytest.mark.done
def test_get_all_load_balancers():
    response = client.get_all_load_balancers()
    assert len(response) > 1

@pytest.mark.done
def test_get_all_load_balancers_no_full_info_no_tags():
    response = client.get_all_load_balancers(full_information=False, get_tags=False)
    assert len(response) > 1

@pytest.mark.done
def test_get_all_load_balancers_full_info_no_tags():
    response = client.get_all_load_balancers(full_information=True, get_tags=False)
    assert len(response) > 1

@pytest.mark.done
def test_get_all_load_balancers_no_full_info_tags():
    response = client.get_all_load_balancers(full_information=False, get_tags=True)
    assert len(response) > 1

@pytest.mark.done
def test_yield_load_balancers():
    obj = None
    for obj in client.yield_load_balancers():
        break
    assert obj.arn is not None


TARGET_GROUP_ARN = "arn:aws:elasticloadbalancing:us-west-2:123456789012:targetgroup/tg-horey/horey"


def modify_target_group_attributes(desired_attributes, **kwargs):
    """
    Run modify_target_group_attributes against a mocked AWS session.

    :return: Function's return value, Mocked boto3 client
    """

    boto_client = MagicMock()
    boto_client.can_paginate.return_value = False
    for name in ["describe_target_groups", "describe_target_group_attributes", "modify_target_group_attributes"]:
        method = getattr(boto_client, name)
        method.__name__ = name
        method.__self__ = boto_client
    boto_client.describe_target_groups.return_value = {"TargetGroups": [
        {"TargetGroupArn": TARGET_GROUP_ARN, "TargetGroupName": "tg-horey", "Protocol": "HTTP", "TargetType": "ip"}]}
    boto_client.describe_target_group_attributes.return_value = {"Attributes": [
        {"Key": "deregistration_delay.timeout_seconds", "Value": "60"},
        {"Key": "stickiness.enabled", "Value": "true"},
        {"Key": "stickiness.type", "Value": "lb_cookie"},
        {"Key": "stickiness.app_cookie.cookie_name", "Value": ""}]}
    boto_client.modify_target_group_attributes.return_value = {"Attributes": []}

    target_group = ELBV2TargetGroup({})
    target_group.region = Region.get_region("us-west-2")
    target_group.name = "tg-horey"
    target_group.attributes = desired_attributes

    with patch.object(ELBV2Client, "get_session_client", return_value=boto_client), \
            patch.object(ELBV2Client, "account_id", "123456789012", create=True), \
            patch.object(ELBV2Client, "generate_cache_file_path", return_value=None), \
            patch.object(ELBV2Client, "clear_cache"), \
            patch.object(AWSAccount, "get_aws_account"):
        return client.modify_target_group_attributes(target_group, **kwargs), boto_client


def test_modify_target_group_attributes_declarative():
    ret, boto_client = modify_target_group_attributes([{"Key": "deregistration_delay.timeout_seconds", "Value": "30"}])
    assert ret is True
    boto_client.modify_target_group_attributes.assert_called_once_with(
        TargetGroupArn=TARGET_GROUP_ARN,
        Attributes=[{"Key": "deregistration_delay.timeout_seconds", "Value": "30"},
                    {"Key": "stickiness.enabled", "Value": "false"}])


def test_modify_target_group_attributes_not_declarative():
    ret, boto_client = modify_target_group_attributes([{"Key": "deregistration_delay.timeout_seconds", "Value": "30"}],
                                                      declarative=False)
    assert ret is True
    boto_client.modify_target_group_attributes.assert_called_once_with(
        TargetGroupArn=TARGET_GROUP_ARN,
        Attributes=[{"Key": "deregistration_delay.timeout_seconds", "Value": "30"}])


@pytest.mark.parametrize("declarative", [True, False])
def test_modify_target_group_attributes_no_changes(declarative):
    ret, boto_client = modify_target_group_attributes([{"Key": "deregistration_delay.timeout_seconds", "Value": "60"},
                                                       {"Key": "stickiness.enabled", "Value": "true"}],
                                                      declarative=declarative)
    assert ret is False
    boto_client.modify_target_group_attributes.assert_not_called()


def test_modify_target_group_attributes_not_set():
    with pytest.raises(ValueError, match="attributes were not set"):
        modify_target_group_attributes(None)
