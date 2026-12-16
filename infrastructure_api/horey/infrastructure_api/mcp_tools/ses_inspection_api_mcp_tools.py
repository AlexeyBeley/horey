"""
MCP tools of horey.infrastructure_api SESInspectionAPI: read-only SES account, identities, configuration sets,
dedicated IPs, suppression counts, sending statistics and receipt rules. Email addresses are never returned.
"""

from typing import Any

from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools
from horey.infrastructure_api.ses_inspection_api import SESInspectionAPI


class SESInspectionAPIMCPTools(BaseMCPTools):
    """
    SESInspectionAPI tools.
    """

    def ses(self, configuration_name: str | None) -> SESInspectionAPI:
        """
        SESInspectionAPI of the configuration environment.
        """

        return SESInspectionAPI(self.environment_api(configuration_name))

    # pylint: disable= too-many-locals
    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def sesv2_get_account(region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the SES account: production access (false - sandbox, can send only to verified addresses), sending
            enabled, enforcement status (HEALTHY / PROBATION / SHUTDOWN), 24h quota, sent in the last 24h, max send rate,
            account suppression reasons, VDM, details (use case, review status). region: default the environment region.
            """
            return to_snake(self.ses(configuration_name).get_account(region=region))

        @self.registry.tool(read_only=True)
        def sesv2_list_email_identities(name_contains: str = "", limit: int = 50, region: str = "",
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the SES identities: name (domains; email identities masked "***@domain"), type, verification status,
            sending enabled. name_contains: case-insensitive substring. limit: 1-500; truncated: more exist.
            """
            identities, truncated = self.ses(configuration_name).list_email_identities(
                name_contains=name_contains, limit=limit, region=region)
            return page(to_snake(identities), truncated)

        @self.registry.tool(read_only=True)
        def sesv2_get_email_identity(identity: str, region: str = "",
                                     configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an SES identity (domain or email address): type, verification status and info, DKIM signing status and
            token count, MAIL FROM domain and status, default configuration set, sending enabled, feedback forwarding,
            policy NAMES, tags. Use it when sending fails with "Email address is not verified" or DKIM/SPF problems.
            """
            return to_snake(self.ses(configuration_name).get_email_identity(identity, region=region))

        @self.registry.tool(read_only=True)
        def sesv2_list_configuration_sets(limit: int = 50, region: str = "",
                                          configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the SES configuration set names. Details with sesv2_get_configuration_set. limit: 1-500.
            """
            names, truncated = self.ses(configuration_name).list_configuration_sets(limit=limit, region=region)
            return page(names, truncated)

        @self.registry.tool(read_only=True)
        def sesv2_get_configuration_set(name: str, region: str = "",
                                        configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an SES configuration set: sending, reputation, tracking, suppression, delivery (TLS policy, dedicated IP
            pool) and VDM options, and the event destinations (type: SNS / Kinesis Firehose / CloudWatch / EventBridge /
            Pinpoint, enabled, matching event types, target ARNs). Use it when bounce/complaint events don't arrive.
            """
            return to_snake(self.ses(configuration_name).get_configuration_set(name, region=region))

        @self.registry.tool(read_only=True)
        def sesv2_list_dedicated_ip_pools(region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the SES dedicated IP pool names. IPs with sesv2_get_dedicated_ips.
            """
            return {"items": self.ses(configuration_name).list_dedicated_ip_pools(region=region)}

        @self.registry.tool(read_only=True)
        def sesv2_get_dedicated_ips(pool_name: str = "", region: str = "",
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the SES dedicated IPs of a pool (empty - all): IP, warmup status and percentage, pool.
            """
            return {"items": to_snake(self.ses(configuration_name).get_dedicated_ips(pool_name=pool_name,
                                                                                     region=region))}

        @self.registry.tool(read_only=True)
        def sesv2_get_suppressed_destination_summary(max_scanned: int = 100000, region: str = "",
                                                     configuration_name: str | None = None) -> dict[str, Any]:
            """
            Count the account-level suppressed destinations by reason (BOUNCE, COMPLAINT). Counts only: the addresses
            are never returned. max_scanned: stop counting after this many (truncated: more exist).
            """
            result = self.ses(configuration_name).count_suppressed_destinations(max_scanned=max_scanned, region=region)
            return {"counts_by_reason": result["Counts"], "scanned": result["Scanned"],
                    "truncated": result["Truncated"]}

        @self.registry.tool(read_only=True)
        def ses_get_send_statistics(region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get the SES sending statistics of the last two weeks, 15-minute buckets, oldest first: delivery attempts,
            bounces, complaints, rejects; plus the totals and bounce / complaint rates. Use it for reputation problems.
            """
            points = self.ses(configuration_name).get_send_statistics(region=region)
            totals = {key: sum(point.get(key, 0) for point in points)
                      for key in ["DeliveryAttempts", "Bounces", "Complaints", "Rejects"]}
            attempts = totals["DeliveryAttempts"]
            return {"totals": to_snake(totals),
                    "bounce_rate": round(totals["Bounces"] / attempts, 4) if attempts else None,
                    "complaint_rate": round(totals["Complaints"] / attempts, 4) if attempts else None,
                    "items": to_snake(points)}

        @self.registry.tool(read_only=True)
        def ses_list_receipt_rule_sets(region: str = "", configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the SES receipt (inbound email) rule sets: name, created. The active one with
            ses_describe_active_receipt_rule_set. Receiving is available only in some regions.
            """
            return {"items": to_snake(self.ses(configuration_name).list_receipt_rule_sets(region=region))}

        @self.registry.tool(read_only=True)
        def ses_describe_active_receipt_rule_set(region: str = "",
                                                 configuration_name: str | None = None) -> dict[str, Any]:
            """
            Describe the active SES receipt rule set: rules in order with enabled, TLS policy, scan enabled, recipients
            (domains; addresses masked) and actions (S3 bucket and prefix, SNS topic, Lambda function, stop, bounce...).
            Use it when inbound email does not arrive.
            """
            return to_snake(self.ses(configuration_name).describe_active_receipt_rule_set(region=region))
