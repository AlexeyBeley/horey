"""
Read-only inspection of SES (v2 and the v1 receiving / statistics APIs). Email addresses are never returned:
the local part of email-address identities and receipt rule recipients is masked, suppressed destinations are only
counted. No message contents, templates or contacts.
"""

import re
from typing import Any

from horey.infrastructure_api.inspection_api import InspectionAPI


class SESInspectionAPI(InspectionAPI):
    """
    SES account, identities, configuration sets, dedicated IPs, suppression counts, statistics, receipt rules.
    """

    AWS_OPERATIONS = {
        "sesv2": {"get_account": "ses:GetAccount",
                  "list_email_identities": "ses:ListEmailIdentities",
                  "get_email_identity": "ses:GetEmailIdentity",
                  "list_configuration_sets": "ses:ListConfigurationSets",
                  "get_configuration_set": "ses:GetConfigurationSet",
                  "get_configuration_set_event_destinations": "ses:GetConfigurationSetEventDestinations",
                  "list_dedicated_ip_pools": "ses:ListDedicatedIpPools",
                  "get_dedicated_ips": "ses:GetDedicatedIps",
                  "list_suppressed_destinations": "ses:ListSuppressedDestinations"},
        "ses": {"get_send_statistics": "ses:GetSendStatistics",
                "list_receipt_rule_sets": "ses:ListReceiptRuleSets",
                "describe_active_receipt_rule_set": "ses:DescribeActiveReceiptRuleSet"},
    }

    EMAIL_PATTERN = re.compile(r"[^\s@<>\"',;]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

    @classmethod
    def mask_email(cls, value: Any) -> Any:
        """
        Email addresses in a string (or nested structure) with the local part masked: "***@horey.com".
        """

        if isinstance(value, str):
            return cls.EMAIL_PATTERN.sub(r"***@\1", value)
        if isinstance(value, list):
            return [cls.mask_email(item) for item in value]
        if isinstance(value, dict):
            return {key: cls.mask_email(item) for key, item in value.items()}
        return value

    def get_account(self, region: str = "") -> dict[str, Any]:
        """
        SES account: production access, sending, quota, suppression and VDM settings.
        The contact details (additional contact email addresses) are removed.
        """

        account = self.aws_api.sesv2_client.get_account_raw(self.get_region(region))
        (account.get("Details") or {}).pop("AdditionalContactEmailAddresses", None)
        return self.mask_email(account)

    def list_email_identities(self, name_contains: str = "", limit: int | None = None,
                              region: str = "") -> tuple[list[dict[str, Any]], bool]:
        """
        Identities (email identity names masked).
        """

        identities, truncated = self.take(
            self.aws_api.sesv2_client.yield_list_email_identities_raw(self.get_region(region)), self.clamp_limit(limit),
            predicate=lambda item: self.contains(item.get("IdentityName"), name_contains))
        return self.mask_email(identities), truncated

    def get_email_identity(self, identity: str, region: str = "") -> dict[str, Any]:
        """
        Identity verification, DKIM, MAIL FROM, configuration set, feedback forwarding; policy NAMES only.
        """

        response = self.aws_api.sesv2_client.get_email_identity_raw(self.get_region(region), {"EmailIdentity": identity})
        response["PolicyNames"] = sorted((response.pop("Policies", None) or {}).keys())
        dkim = response.get("DkimAttributes") or {}
        if "Tokens" in dkim:
            dkim["TokenCount"] = len(dkim.pop("Tokens"))
        response["IdentityName"] = identity
        return self.mask_email(response)

    def list_configuration_sets(self, limit: int | None = None, region: str = "") -> tuple[list[str], bool]:
        """
        Configuration set names.
        """

        return self.take(self.aws_api.sesv2_client.yield_list_configuration_sets_raw(self.get_region(region)),
                         self.clamp_limit(limit))

    def get_configuration_set(self, name: str, region: str = "") -> dict[str, Any]:
        """
        Configuration set options with "EventDestinations".
        """

        sesv2_client = self.aws_api.sesv2_client
        configuration_set = sesv2_client.get_configuration_set_raw(self.get_region(region),
                                                                   {"ConfigurationSetName": name})
        configuration_set["EventDestinations"] = sesv2_client.get_configuration_set_event_destinations_raw(
            self.get_region(region), {"ConfigurationSetName": name}).get("EventDestinations", [])
        return configuration_set

    def list_dedicated_ip_pools(self, region: str = "") -> list[str]:
        """
        Dedicated IP pool names.
        """

        pools, _ = self.take(self.aws_api.sesv2_client.yield_list_dedicated_ip_pools_raw(self.get_region(region)),
                             self.MAX_LIMIT)
        return pools

    def get_dedicated_ips(self, pool_name: str = "", region: str = "") -> list[dict[str, Any]]:
        """
        Dedicated IPs (warmup status and percentage, pool), of a pool or all.
        """

        request = {"PoolName": pool_name} if pool_name else {}
        ips, _ = self.take(self.aws_api.sesv2_client.yield_get_dedicated_ips_raw(self.get_region(region), request),
                           self.MAX_LIMIT)
        return ips

    def count_suppressed_destinations(self, max_scanned: int = 100000, region: str = "") -> dict[str, Any]:
        """
        Suppressed destinations counted by reason. The addresses are read only to count them, never returned.

        :return: {"BOUNCE": n, "COMPLAINT": n, "Scanned": n, "Truncated": bool}
        """

        counts: dict[str, Any] = {}
        scanned = 0
        truncated = False
        for summary in self.aws_api.sesv2_client.yield_list_suppressed_destinations_raw(self.get_region(region)):
            if scanned == max_scanned:
                truncated = True
                break
            scanned += 1
            counts[summary.get("Reason")] = counts.get(summary.get("Reason"), 0) + 1
        return {"Counts": counts, "Scanned": scanned, "Truncated": truncated}

    def get_send_statistics(self, region: str = "") -> list[dict[str, Any]]:
        """
        Last two weeks of sending statistics (15-minute buckets), oldest first.
        """

        points = self.aws_api.ses_client.get_send_statistics_raw(self.get_region(region)).get("SendDataPoints", [])
        return sorted(points, key=lambda point: point["Timestamp"])

    def list_receipt_rule_sets(self, region: str = "") -> list[dict[str, Any]]:
        """
        Receipt rule sets (name, created).
        """

        rule_sets, _ = self.take(self.aws_api.ses_client.yield_list_receipt_rule_sets_raw(self.get_region(region)),
                                 self.MAX_LIMIT)
        return rule_sets

    def describe_active_receipt_rule_set(self, region: str = "") -> dict[str, Any]:
        """
        The active receipt rule set and its rules (recipient and sender addresses masked).
        """

        active = self.aws_api.ses_client.describe_active_receipt_rule_set_raw(self.get_region(region))
        return self.mask_email({"Metadata": active.get("Metadata"), "Rules": active.get("Rules", [])})
