"""
Read-only inspection of EKS control-plane resources: clusters, node groups, Fargate profiles, add-ons, access entries.
No Kubernetes API access (pods, logs, secrets): the MCP service has no cluster authentication.
"""

from collections.abc import Callable
from typing import Any

from horey.aws_api.aws_clients.eks_client import EKSClient
from horey.infrastructure_api.inspection_api import InspectionAPI


class EKSInspectionAPI(InspectionAPI):
    """
    EKS clusters and their node groups, Fargate profiles, add-ons and access entries.
    """

    AWS_OPERATIONS = {
        "eks": {"list_clusters": "eks:ListClusters",
                "describe_cluster": "eks:DescribeCluster",
                "list_nodegroups": "eks:ListNodegroups",
                "describe_nodegroup": "eks:DescribeNodegroup",
                "list_fargate_profiles": "eks:ListFargateProfiles",
                "describe_fargate_profile": "eks:DescribeFargateProfile",
                "list_addons": "eks:ListAddons",
                "describe_addon": "eks:DescribeAddon",
                "list_access_entries": "eks:ListAccessEntries",
                "describe_access_entry": "eks:DescribeAccessEntry"},
    }

    def list_clusters(self, name_contains: str = "", limit: int | None = None) -> tuple[list[str], bool]:
        """
        Cluster names.
        """

        return self.take(self.aws_api.eks_client.yield_list_clusters_raw(self.region), self.clamp_limit(limit),
                         predicate=lambda name: self.contains(name, name_contains))

    def get_cluster(self, cluster_name: str) -> dict[str, Any]:
        """
        DescribeCluster cluster (no certificate authority data).
        """

        cluster = self.aws_api.eks_client.describe_cluster_raw(self.region, {"name": cluster_name})["cluster"]
        cluster.pop("certificateAuthority", None)
        return cluster

    # (EKSClient list method, EKSClient describe method, describe name argument, describe result key)
    NODEGROUPS = (EKSClient.yield_list_nodegroups_raw, EKSClient.describe_nodegroup_raw, "nodegroupName", "nodegroup")
    FARGATE_PROFILES = (EKSClient.yield_list_fargate_profiles_raw, EKSClient.describe_fargate_profile_raw,
                        "fargateProfileName", "fargateProfile")
    ADDONS = (EKSClient.yield_list_addons_raw, EKSClient.describe_addon_raw, "addonName", "addon")
    ACCESS_ENTRIES = (EKSClient.yield_list_access_entries_raw, EKSClient.describe_access_entry_raw, "principalArn",
                      "accessEntry")

    def list_described(self, spec: tuple[Callable[..., Any], Callable[..., Any], str, str], cluster_name: str,
                       limit: int | None) -> tuple[list[dict[str, Any]], bool]:
        """
        List names of a cluster's sub-resources and describe each.

        :param spec: NODEGROUPS, FARGATE_PROFILES, ADDONS or ACCESS_ENTRIES
        """

        list_method, describe_method, describe_name_key, describe_result_key = spec
        eks_client = self.aws_api.eks_client
        names, truncated = self.take(list_method(eks_client, self.region, {"clusterName": cluster_name}),
                                     self.clamp_limit(limit))
        return [describe_method(eks_client, self.region, {"clusterName": cluster_name, describe_name_key: name})[
            describe_result_key] for name in names], truncated

    def list_nodegroups(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Node groups, described.
        """

        return self.list_described(self.NODEGROUPS, cluster_name, limit)

    def get_nodegroup(self, cluster_name: str, nodegroup_name: str) -> dict[str, Any]:
        """
        DescribeNodegroup nodegroup.
        """

        return self.aws_api.eks_client.describe_nodegroup_raw(
            self.region, {"clusterName": cluster_name, "nodegroupName": nodegroup_name})["nodegroup"]

    def list_fargate_profiles(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Fargate profiles, described.
        """

        return self.list_described(self.FARGATE_PROFILES, cluster_name, limit)

    def list_addons(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Add-ons, described (configuration values removed).
        """

        addons, truncated = self.list_described(self.ADDONS, cluster_name, limit)
        for addon in addons:
            addon.pop("configurationValues", None)
        return addons, truncated

    def list_access_entries(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Access entries (principal ARN to Kubernetes user and groups), described.
        """

        return self.list_described(self.ACCESS_ENTRIES, cluster_name, limit)
