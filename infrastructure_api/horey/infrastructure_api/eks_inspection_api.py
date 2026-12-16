"""
Read-only inspection of EKS control-plane resources: clusters, node groups, Fargate profiles, add-ons, access entries.
No Kubernetes API access (pods, logs, secrets): the MCP service has no cluster authentication.
"""

from typing import Any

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

        return self.take("eks", "list_clusters", "clusters", self.clamp_limit(limit),
                         predicate=lambda name: self.contains(name, name_contains))

    def get_cluster(self, cluster_name: str) -> dict[str, Any]:
        """
        DescribeCluster cluster (no certificate authority data).
        """

        cluster = self.call("eks", "describe_cluster", name=cluster_name)["cluster"]
        cluster.pop("certificateAuthority", None)
        return cluster

    # (list operation, list key, describe operation, describe name argument, describe result key)
    NODEGROUPS = ("list_nodegroups", "nodegroups", "describe_nodegroup", "nodegroupName", "nodegroup")
    FARGATE_PROFILES = ("list_fargate_profiles", "fargateProfileNames", "describe_fargate_profile", "fargateProfileName",
                        "fargateProfile")
    ADDONS = ("list_addons", "addons", "describe_addon", "addonName", "addon")
    ACCESS_ENTRIES = ("list_access_entries", "accessEntries", "describe_access_entry", "principalArn", "accessEntry")

    def list_described(self, spec: tuple[str, str, str, str, str], cluster_name: str,
                       limit: int | None) -> tuple[list[dict[str, Any]], bool]:
        """
        List names of a cluster's sub-resources and describe each.

        :param spec: NODEGROUPS, FARGATE_PROFILES, ADDONS or ACCESS_ENTRIES
        """

        list_operation, list_key, describe_operation, describe_name_key, describe_result_key = spec
        names, truncated = self.take("eks", list_operation, list_key, self.clamp_limit(limit), clusterName=cluster_name)
        return [self.call("eks", describe_operation, clusterName=cluster_name,
                          **{describe_name_key: name})[describe_result_key] for name in names], truncated

    def list_nodegroups(self, cluster_name: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Node groups, described.
        """

        return self.list_described(self.NODEGROUPS, cluster_name, limit)

    def get_nodegroup(self, cluster_name: str, nodegroup_name: str) -> dict[str, Any]:
        """
        DescribeNodegroup nodegroup.
        """

        return self.call("eks", "describe_nodegroup", clusterName=cluster_name, nodegroupName=nodegroup_name)["nodegroup"]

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
