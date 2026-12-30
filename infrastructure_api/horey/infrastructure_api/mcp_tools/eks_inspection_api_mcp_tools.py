"""
MCP tools of horey.infrastructure_api EKSInspectionAPI: read-only EKS clusters, node groups, Fargate profiles,
add-ons and access entries. No Kubernetes API tools: the MCP service has no cluster authentication.
"""

from typing import Any

from horey.infrastructure_api.eks_inspection_api import EKSInspectionAPI
from horey.infrastructure_api.mcp_tools.aws_format import page, to_snake
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


class EKSInspectionAPIMCPTools(BaseMCPTools):
    """
    EKSInspectionAPI tools.
    """

    def eks(self, configuration_name: str | None) -> EKSInspectionAPI:
        """
        EKSInspectionAPI of the configuration environment.
        """

        return EKSInspectionAPI(self.environment_api(configuration_name))

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        @self.registry.tool(read_only=True)
        def eks_list_clusters(name_contains: str = "", limit: int = 50,
                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the EKS cluster names of the environment region. Details with eks_get_cluster.
            name_contains: case-insensitive substring. limit: 1-500; truncated: more exist.
            """
            names, truncated = self.eks(configuration_name).list_clusters(name_contains=name_contains, limit=limit)
            return page(names, truncated)

        @self.registry.tool(read_only=True)
        def eks_get_cluster(cluster_name: str, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get an EKS cluster: version, platform version, status, endpoint and its public/private access (public CIDRs),
            VPC config (subnets, security groups, cluster security group), logging config, OIDC issuer, access config
            (authentication mode), upgrade policy, health issues, tags. Use it when kubectl can't connect or nodes
            can't join. The certificate authority data is not returned.
            """
            return to_snake(self.eks(configuration_name).get_cluster(cluster_name))

        @self.registry.tool(read_only=True)
        def eks_list_nodegroups(cluster_name: str, limit: int = 50,
                                configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the managed node groups of an EKS cluster with details: status, version and release, AMI and capacity
            type, instance types, scaling config (min/max/desired), subnets, launch template, labels, taints, update
            config, health issues (e.g. NodeCreationFailure, AsgInstanceLaunchFailures). limit: 1-500.
            """
            nodegroups, truncated = self.eks(configuration_name).list_nodegroups(cluster_name, limit=limit)
            return page(to_snake(nodegroups), truncated)

        @self.registry.tool(read_only=True)
        def eks_get_nodegroup(cluster_name: str, nodegroup_name: str,
                              configuration_name: str | None = None) -> dict[str, Any]:
            """
            Get one EKS managed node group: the eks_list_nodegroups details, including health issues and the
            auto scaling groups backing it.
            """
            return to_snake(self.eks(configuration_name).get_nodegroup(cluster_name, nodegroup_name))

        @self.registry.tool(read_only=True)
        def eks_list_fargate_profiles(cluster_name: str, limit: int = 50,
                                      configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the Fargate profiles of an EKS cluster with details: status, pod execution role, subnets, selectors
            (namespace and labels), health. Use it when pods stay Pending on Fargate. limit: 1-500.
            """
            profiles, truncated = self.eks(configuration_name).list_fargate_profiles(cluster_name, limit=limit)
            return page(to_snake(profiles), truncated)

        @self.registry.tool(read_only=True)
        def eks_list_addons(cluster_name: str, limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the add-ons of an EKS cluster with details: version, status, health issues, service account role,
            pod identity associations. Configuration values are not returned. limit: 1-500.
            """
            addons, truncated = self.eks(configuration_name).list_addons(cluster_name, limit=limit)
            return page(to_snake(addons), truncated)

        @self.registry.tool(read_only=True)
        def eks_list_access_entries(cluster_name: str, limit: int = 50,
                                    configuration_name: str | None = None) -> dict[str, Any]:
            """
            List the access entries of an EKS cluster: principal ARN, type, Kubernetes user name and groups.
            Use it when an IAM principal gets "Unauthorized" from the cluster. limit: 1-500.
            """
            entries, truncated = self.eks(configuration_name).list_access_entries(cluster_name, limit=limit)
            return page(to_snake(entries), truncated)
