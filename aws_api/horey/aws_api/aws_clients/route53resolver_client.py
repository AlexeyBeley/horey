"""
AWS Route 53 Resolver client.
"""

from horey.aws_api.aws_clients.boto3_client import Boto3Client


class Route53ResolverClient(Boto3Client):
    """
    Route 53 Resolver: rules, rule associations, endpoints.
    """

    def __init__(self, aws_account=None):
        client_name = "route53resolver"
        super().__init__(client_name, aws_account=aws_account)

    def yield_list_resolver_rules_raw(self, region, filters_req=None):
        """
        ListResolverRules "ResolverRules" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListResolverRules request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_resolver_rules, "ResolverRules",
                                        filters_req=filters_req)

    def yield_list_resolver_rule_associations_raw(self, region, filters_req=None):
        """
        ListResolverRuleAssociations "ResolverRuleAssociations" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListResolverRuleAssociations request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).list_resolver_rule_associations, "ResolverRuleAssociations",
            filters_req=filters_req)

    def yield_list_resolver_endpoints_raw(self, region, filters_req=None):
        """
        ListResolverEndpoints "ResolverEndpoints" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListResolverEndpoints request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).list_resolver_endpoints, "ResolverEndpoints",
            filters_req=filters_req)

    def yield_list_resolver_endpoint_ip_addresses_raw(self, region, filters_req=None):
        """
        ListResolverEndpointIpAddresses "IpAddresses" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListResolverEndpointIpAddresses request
        :return:
        """

        yield from self.yield_items_raw(
            self.get_session_client(region=region).list_resolver_endpoint_ip_addresses, "IpAddresses",
            filters_req=filters_req)
