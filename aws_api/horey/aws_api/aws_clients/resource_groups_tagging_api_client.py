"""
AWS Resource Groups Tagging API client.
"""

from horey.aws_api.aws_clients.boto3_client import Boto3Client


class ResourceGroupsTaggingAPIClient(Boto3Client):
    """
    Resource Groups Tagging API: resources of any service by tag.
    """

    def __init__(self, aws_account=None):
        client_name = "resourcegroupstaggingapi"
        super().__init__(client_name, aws_account=aws_account)

    def yield_get_resources_raw(self, region, filters_req=None):
        """
        GetResources "ResourceTagMappingList" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetResources request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).get_resources, "ResourceTagMappingList",
                                        filters_req=filters_req)
