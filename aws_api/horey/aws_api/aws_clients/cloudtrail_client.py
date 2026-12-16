"""
AWS CloudTrail client: management events lookup and trails.
"""

import datetime
from collections.abc import Iterator
from typing import Any

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.base_entities.region import Region
from horey.h_logger import get_logger

logger = get_logger()


class CloudTrailClient(Boto3Client):
    """
    CloudTrail API calls. Returns the raw boto3 dicts, there are no entity classes.

    LookupEvents limits:
    * Management events only, of the last 90 days. An event shows up 5-15 minutes after the call.
    * 2 requests per second per account and region. Pages are requested one at a time and only while the caller
      iterates, so stop iterating to stop requesting. Do not run more than one lookup per region at a time.
      Throttling is retried by botocore.
    * One lookup attribute per request: yield_events_matching_raw sends the most selective one and filters the
      others client side.
    * Global service events (IAM, STS, CloudFront, Route 53) are recorded in us-east-1 only.
    """

    # The LookupEvents AttributeKeys, most selective first: the order the attribute sent to AWS is chosen in.
    LOOKUP_ATTRIBUTE_KEYS = ("EventId", "AccessKeyId", "Username", "ResourceName", "EventName", "EventSource",
                             "ResourceType", "ReadOnly")
    # LookupEvents page size limit.
    MAX_RESULTS = 50
    # LookupEvents history.
    MAX_LOOKBACK = datetime.timedelta(days=90)

    def __init__(self, aws_account=None):
        client_name = "cloudtrail"
        super().__init__(client_name, aws_account=aws_account)

    def yield_events_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """
        LookupEvents items, newest first, page by page while iterated. Errors raised at once as AWSAPIError
        (throttling is retried by botocore).

        :param region:
        :param filters_req: StartTime, EndTime (datetime), LookupAttributes (exactly one
            {"AttributeKey", "AttributeValue"}), EventCategory, MaxResults (<= 50, the page size)
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).lookup_events, "Events",
                                        filters_req=filters_req)

    @classmethod
    def get_lookup_attribute(cls, attributes: dict[str, str]) -> tuple[str, str] | None:
        """
        The attribute to send to AWS: the first given one in LOOKUP_ATTRIBUTE_KEYS order.

        :param attributes: {AttributeKey: value}, empty values ignored
        :return: (AttributeKey, value) or None
        """

        for key in cls.LOOKUP_ATTRIBUTE_KEYS:
            if attributes.get(key):
                return key, attributes[key]
        return None

    @staticmethod
    def event_matches(event: dict[str, Any], key: str, value: str) -> bool:
        """
        A LookupEvents item has the attribute value. Case-sensitive equality, like the AWS lookup.

        :param event: LookupEvents item
        :param key: LookupEvents AttributeKey
        :param value: e.g. "user-horey"; "true"/"false" for ReadOnly
        :return:
        """

        if key in ("ResourceName", "ResourceType"):
            return any(resource.get(key) == value for resource in event.get("Resources") or [])
        return event.get(key) == value

    def yield_events_matching_raw(self, region: Region, start_time: datetime.datetime,
                                  end_time: datetime.datetime | None = None,
                                  attributes: dict[str, str] | None = None) -> Iterator[dict[str, Any]]:
        """
        LookupEvents items matching all the attributes, newest first. The most selective attribute is sent to AWS,
        the others are matched client side, so a selective first attribute saves requests.

        :param region:
        :param start_time:
        :param end_time: None - now
        :param attributes: {AttributeKey: value}, e.g. {"Username": "user-horey", "EventSource":
            "iam.amazonaws.com"}; ReadOnly as "true"/"false". Empty values ignored.
        :return:
        """

        attributes = {key: value for key, value in (attributes or {}).items() if value}
        unknown = sorted(set(attributes) - set(self.LOOKUP_ATTRIBUTE_KEYS))
        if unknown:
            raise ValueError(f"Unknown lookup attributes {unknown}, expected some of {self.LOOKUP_ATTRIBUTE_KEYS}")

        request: dict[str, Any] = {"StartTime": start_time, "MaxResults": self.MAX_RESULTS}
        if end_time is not None:
            request["EndTime"] = end_time
        lookup_attribute = self.get_lookup_attribute(attributes)
        if lookup_attribute is not None:
            request["LookupAttributes"] = [{"AttributeKey": lookup_attribute[0],
                                            "AttributeValue": lookup_attribute[1]}]
            del attributes[lookup_attribute[0]]

        for event in self.yield_events_raw(region, filters_req=request):
            if all(self.event_matches(event, key, value) for key, value in attributes.items()):
                yield event

    def describe_trails_raw(self, region: Region, filters_req: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """
        Trails of the region, including the multi-region and organization trails applying to it.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: trailNameList, includeShadowTrails (AWS default True: trails of other regions too)
        :return: trailList items
        """

        return self.call_raw(self.get_session_client(region=region).describe_trails,
                             filters_req=filters_req).get("trailList", [])

    def get_trail_status_raw(self, region: Region, trail_arn: str) -> dict[str, Any]:
        """
        Trail logging status: IsLogging, LatestDeliveryTime, LatestCloudWatchLogsDeliveryTime, errors...
        Errors raised at once as AWSAPIError.

        :param region: the trail home region
        :param trail_arn:
        :return: GetTrailStatus response without ResponseMetadata
        """

        return self.call_raw(self.get_session_client(region=region).get_trail_status,
                             filters_req={"Name": trail_arn})
