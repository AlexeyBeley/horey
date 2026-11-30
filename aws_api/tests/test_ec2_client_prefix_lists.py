"""
Testing EC2 client managed prefix lists. Offline: the boto3 EC2 client is stubbed.

"""

import pytest
import boto3
from botocore.stub import Stubber

from horey.aws_api.aws_clients.ec2_client import EC2Client
from horey.aws_api.aws_services_entities.managed_prefix_list import ManagedPrefixList
from horey.aws_api.base_entities.region import Region

# pylint: disable= missing-function-docstring

PREFIX_LIST_ID = "pl-horey"
NAME_FILTER = {"Filters": [{"Name": "prefix-list-name", "Values": ["prefix-list-horey"]}]}
ID_FILTER = {"Filters": [{"Name": "prefix-list-id", "Values": [PREFIX_LIST_ID]}]}


def make_prefix_list_dict(state: str = "create-complete", version: int = 1, max_entries: int = 10) -> dict:
    return {"PrefixListId": PREFIX_LIST_ID, "AddressFamily": "IPv4", "State": state,
            "PrefixListArn": f"arn:aws:ec2:us-east-1:123456789012:prefix-list/{PREFIX_LIST_ID}",
            "PrefixListName": "prefix-list-horey", "MaxEntries": max_entries, "Version": version,
            "Tags": [{"Key": "Name", "Value": "prefix-list-horey"}], "OwnerId": "123456789012"}


def make_prefix_list(entries: list[tuple[str, str | None]], max_entries: int = 10) -> ManagedPrefixList:
    prefix_list = ManagedPrefixList({})
    prefix_list.region = Region.get_region("us-east-1")
    prefix_list.name = "prefix-list-horey"
    prefix_list.address_family = "IPv4"
    prefix_list.max_entries = max_entries
    prefix_list.tags = [{"Key": "Name", "Value": "prefix-list-horey"}]
    prefix_list.entries = [ManagedPrefixList.Entry({"Cidr": cidr, "Description": description}
                                                   if description is not None else {"Cidr": cidr})
                           for cidr, description in entries]
    return prefix_list


def make_existing(entries: list[tuple[str, str | None]]) -> ManagedPrefixList:
    prefix_list = ManagedPrefixList(make_prefix_list_dict(version=3))
    prefix_list.entries = make_prefix_list(entries).entries
    return prefix_list


@pytest.fixture(name="stubbed_client")
def fixture_stubbed_client(monkeypatch: pytest.MonkeyPatch):
    """
    EC2Client whose session client is a stubbed boto3 EC2 client.
    """

    session_client = boto3.client("ec2", region_name="us-east-1", aws_access_key_id="horey",
                                  aws_secret_access_key="horey")
    stubber = Stubber(session_client)
    client = EC2Client()
    monkeypatch.setattr(client, "get_session_client", lambda region=None: session_client)
    monkeypatch.setattr(client, "clear_cache", lambda *args, **kwargs: True)
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


def add_entries_and_associations(stubber: Stubber, entries: list[dict]) -> None:
    stubber.add_response("get_managed_prefix_list_associations", {"PrefixListAssociations": []},
                         {"PrefixListId": PREFIX_LIST_ID})
    stubber.add_response("get_managed_prefix_list_entries", {"Entries": entries}, {"PrefixListId": PREFIX_LIST_ID})


@pytest.mark.unit
def test_prefix_list_from_raw_response():
    prefix_list = ManagedPrefixList(make_prefix_list_dict())
    assert prefix_list.id == PREFIX_LIST_ID
    assert prefix_list.name == "prefix-list-horey"
    assert prefix_list.get_status() == "create-complete"
    assert prefix_list.region.region_mark == "us-east-1"
    assert not prefix_list.aws_managed
    assert ManagedPrefixList({"PrefixListId": "pl-aws-horey", "OwnerId": "AWS"}).aws_managed


@pytest.mark.unit
def test_prefix_list_status_undefined():
    with pytest.raises(ManagedPrefixList.UndefinedStatusError):
        ManagedPrefixList({}).get_status()


@pytest.mark.unit
def test_generate_create_request_optional_description_and_tags():
    prefix_list = make_prefix_list([("10.0.0.0/16", "office-horey"), ("10.1.0.0/16", None)])
    assert prefix_list.generate_create_request() == {
        "PrefixListName": "prefix-list-horey", "MaxEntries": 10, "AddressFamily": "IPv4",
        "Entries": [{"Cidr": "10.0.0.0/16", "Description": "office-horey"}, {"Cidr": "10.1.0.0/16"}],
        "TagSpecifications": [{"ResourceType": "prefix-list", "Tags": [{"Key": "Name",
                                                                        "Value": "prefix-list-horey"}]}]}
    prefix_list.tags = []
    assert "TagSpecifications" not in prefix_list.generate_create_request()


@pytest.mark.unit
def test_entries_add_request():
    existing = make_existing([("10.0.0.0/16", "office-horey"), ("10.2.0.0/16", "old-horey")])
    desired = make_prefix_list([("10.0.0.0/16", "office-horey-2"), ("10.1.0.0/16", None)])
    assert existing.get_entries_modify_request(desired, declarative=False) == {
        "CurrentVersion": 3, "PrefixListId": PREFIX_LIST_ID,
        "AddEntries": [{"Cidr": "10.0.0.0/16", "Description": "office-horey-2"}, {"Cidr": "10.1.0.0/16"}]}
    assert existing.get_entries_modify_request(make_prefix_list([("10.0.0.0/16", "office-horey")]),
                                               declarative=False) is None


@pytest.mark.unit
def test_entries_declarative_request():
    existing = make_existing([("10.0.0.0/16", "office-horey"), ("10.2.0.0/16", "old-horey")])
    desired = make_prefix_list([("10.0.0.0/16", "office-horey-2"), ("10.1.0.0/16", "new-horey")])
    assert existing.get_entries_modify_request(desired, declarative=True) == {
        "CurrentVersion": 3, "PrefixListId": PREFIX_LIST_ID,
        "AddEntries": [{"Cidr": "10.0.0.0/16", "Description": "office-horey-2"},
                       {"Cidr": "10.1.0.0/16", "Description": "new-horey"}],
        "RemoveEntries": [{"Cidr": "10.2.0.0/16"}]}


@pytest.mark.unit
def test_entries_declarative_request_remove_only():
    existing = make_existing([("10.0.0.0/16", "office-horey"), ("10.2.0.0/16", "old-horey")])
    assert existing.get_entries_modify_request(make_prefix_list([("10.0.0.0/16", "office-horey")]),
                                               declarative=True) == {
        "CurrentVersion": 3, "PrefixListId": PREFIX_LIST_ID, "RemoveEntries": [{"Cidr": "10.2.0.0/16"}]}
    assert existing.get_entries_modify_request(make_existing([("10.0.0.0/16", "office-horey"),
                                                              ("10.2.0.0/16", "old-horey")]), declarative=True) is None


@pytest.mark.unit
def test_provision_creates_and_waits(stubbed_client):
    client, stubber = stubbed_client
    prefix_list = make_prefix_list([("10.0.0.0/16", "office-horey")])
    stubber.add_response("describe_managed_prefix_lists", {"PrefixLists": []}, NAME_FILTER)
    stubber.add_response("create_managed_prefix_list",
                         {"PrefixList": make_prefix_list_dict(state="create-in-progress")},
                         prefix_list.generate_create_request())
    stubber.add_response("describe_managed_prefix_lists", {"PrefixLists": [make_prefix_list_dict()]}, ID_FILTER)
    client.provision_managed_prefix_list(prefix_list)
    assert prefix_list.id == PREFIX_LIST_ID
    assert prefix_list.state == "create-complete"


@pytest.mark.unit
def test_provision_existing_resizes_then_modifies(stubbed_client):
    client, stubber = stubbed_client
    prefix_list = make_prefix_list([("10.0.0.0/16", "office-horey")], max_entries=20)
    stubber.add_response("describe_managed_prefix_lists", {"PrefixLists": [make_prefix_list_dict(version=3)]},
                         NAME_FILTER)
    stubber.add_response("modify_managed_prefix_list",
                         {"PrefixList": make_prefix_list_dict(state="modify-in-progress", version=3)},
                         {"PrefixListId": PREFIX_LIST_ID, "CurrentVersion": 3, "MaxEntries": 20})
    stubber.add_response("describe_managed_prefix_lists",
                         {"PrefixLists": [make_prefix_list_dict(state="modify-complete", version=4, max_entries=20)]},
                         ID_FILTER)
    add_entries_and_associations(stubber, [{"Cidr": "10.2.0.0/16", "Description": "old-horey"}])
    stubber.add_response("modify_managed_prefix_list",
                         {"PrefixList": make_prefix_list_dict(state="modify-in-progress", version=4)},
                         {"CurrentVersion": 4, "PrefixListId": PREFIX_LIST_ID,
                          "AddEntries": [{"Cidr": "10.0.0.0/16", "Description": "office-horey"}],
                          "RemoveEntries": [{"Cidr": "10.2.0.0/16"}]})
    stubber.add_response("describe_managed_prefix_lists",
                         {"PrefixLists": [make_prefix_list_dict(state="modify-complete", version=5, max_entries=20)]},
                         ID_FILTER)
    client.provision_managed_prefix_list(prefix_list, declarative=True)
    assert prefix_list.id == PREFIX_LIST_ID
    assert prefix_list.version == 5


@pytest.mark.unit
def test_provision_existing_no_change(stubbed_client):
    client, stubber = stubbed_client
    prefix_list = make_prefix_list([("10.0.0.0/16", "office-horey")])
    stubber.add_response("describe_managed_prefix_lists", {"PrefixLists": [make_prefix_list_dict(version=3)]},
                         NAME_FILTER)
    add_entries_and_associations(stubber, [{"Cidr": "10.0.0.0/16", "Description": "office-horey"}])
    client.provision_managed_prefix_list(prefix_list, declarative=True)
    assert prefix_list.id == PREFIX_LIST_ID
    assert prefix_list.version == 3


@pytest.mark.unit
def test_wait_raises_on_failed_state(stubbed_client):
    client, stubber = stubbed_client
    prefix_list = ManagedPrefixList(make_prefix_list_dict(state="modify-in-progress"))
    stubber.add_response("describe_managed_prefix_lists",
                         {"PrefixLists": [make_prefix_list_dict(state="modify-failed")]}, ID_FILTER)
    with pytest.raises(RuntimeError, match="modify-failed"):
        client.wait_for_managed_prefix_list_state(prefix_list, ["modify-complete"])


@pytest.mark.unit
def test_dispose_waits_until_gone(stubbed_client):
    client, stubber = stubbed_client
    prefix_list = ManagedPrefixList(make_prefix_list_dict())
    stubber.add_response("delete_managed_prefix_list",
                         {"PrefixList": make_prefix_list_dict(state="delete-in-progress")},
                         {"PrefixListId": PREFIX_LIST_ID})
    stubber.add_response("describe_managed_prefix_lists", {"PrefixLists": []}, ID_FILTER)
    client.dispose_managed_prefix_list(prefix_list)
    assert prefix_list.state == "delete-in-progress"
