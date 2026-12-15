"""
MCP tools of horey.azure_api. Loaded by horey.mcp, see mcp/README.md.
The configuration file (azure_api_configuration.py|json) sets accounts_file and azure_account.

All the tools are read only. Nothing runs code on a VM or changes a resource. The tools marked
"Azure runs it as a POST" (effective routes/rules, IP flow verify, next hop, backend health, boot diagnostics,
Log Analytics query) change nothing, but Azure implements them as POST operations.
"""

from typing import TYPE_CHECKING, Any

from horey.azure_api.azure_api import AzureAPI
from horey.azure_api.azure_api_configuration_policy import AzureAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# Noise in the SDK dicts.
DROPPED_KEYS = {"etag", "resource_guid", "type"}
AGGREGATIONS = ["average", "maximum", "minimum", "total", "count"]


def _pick(src: Any, fields: list[str]) -> dict[str, Any]:
    return {field: getattr(src, field, None) for field in fields}


def compact(value: Any) -> Any:
    """
    Drop the None / empty values and the noise keys of an SDK dict, recursively.

    :param value:
    :return:
    """

    if isinstance(value, dict):
        ret = {}
        for key, sub_value in value.items():
            if key in DROPPED_KEYS:
                continue
            sub_value = compact(sub_value)
            if sub_value in [None, {}, []]:
                continue
            ret[key] = sub_value
        return ret
    if isinstance(value, list):
        return [compact(sub_value) for sub_value in value]
    return value


def ref_id(ref: Any) -> Any:
    """
    {"id": ...} sub resource reference to the id.

    :param ref:
    :return:
    """

    return ref.get("id") if isinstance(ref, dict) else ref


def summarize_network_interface(nic: dict[str, Any]) -> dict[str, Any]:
    """
    NIC: IPs, accelerated networking, IP forwarding, subnet, NSG, attached VM.

    :param nic:
    :return:
    """

    ip_configurations = []
    for ip_configuration in nic.get("ip_configurations") or []:
        ip_configurations.append(compact({
            "name": ip_configuration.get("name"), "primary": ip_configuration.get("primary"),
            "private_ip_address": ip_configuration.get("private_ip_address"),
            "private_ip_allocation_method": ip_configuration.get("private_ip_allocation_method"),
            "subnet_id": ref_id(ip_configuration.get("subnet")),
            "public_ip_address_id": ref_id(ip_configuration.get("public_ip_address")),
            "load_balancer_backend_address_pool_ids": [
                ref_id(pool) for pool in ip_configuration.get("load_balancer_backend_address_pools") or []],
            "application_gateway_backend_address_pool_ids": [
                ref_id(pool) for pool in ip_configuration.get("application_gateway_backend_address_pools") or []]}))
    return compact({"name": nic.get("name"), "id": nic.get("id"), "location": nic.get("location"),
                    "provisioning_state": nic.get("provisioning_state"), "mac_address": nic.get("mac_address"),
                    "primary": nic.get("primary"),
                    "enable_accelerated_networking": nic.get("enable_accelerated_networking"),
                    "enable_ip_forwarding": nic.get("enable_ip_forwarding"),
                    "virtual_machine_id": ref_id(nic.get("virtual_machine")),
                    "network_security_group_id": ref_id(nic.get("network_security_group")),
                    "dns_settings": nic.get("dns_settings"), "ip_configurations": ip_configurations,
                    "tags": nic.get("tags")})


def summarize_security_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """
    NSG rule to one compact dict.

    :param rule:
    :return:
    """

    return compact({key: rule.get(key) for key in [
        "name", "priority", "direction", "access", "protocol", "source_address_prefix", "source_address_prefixes",
        "source_port_range", "source_port_ranges", "destination_address_prefix", "destination_address_prefixes",
        "destination_port_range", "destination_port_ranges", "description"]})


def summarize_network_security_group(nsg: dict[str, Any]) -> dict[str, Any]:
    """
    NSG: the rules, sorted by direction and priority, and what it is attached to.

    :param nsg:
    :return:
    """

    def sort_key(rule):
        return rule.get("direction") or "", rule.get("priority") or 0

    return compact({"name": nsg.get("name"), "id": nsg.get("id"), "location": nsg.get("location"),
                    "security_rules": [summarize_security_rule(rule)
                                       for rule in sorted(nsg.get("security_rules") or [], key=sort_key)],
                    "default_security_rules": [summarize_security_rule(rule) for rule in
                                               sorted(nsg.get("default_security_rules") or [], key=sort_key)],
                    "subnet_ids": [ref_id(subnet) for subnet in nsg.get("subnets") or []],
                    "network_interface_ids": [ref_id(nic) for nic in nsg.get("network_interfaces") or []],
                    "flow_log_ids": [ref_id(flow_log) for flow_log in nsg.get("flow_logs") or []],
                    "tags": nsg.get("tags")})


def summarize_virtual_network(vnet: dict[str, Any]) -> dict[str, Any]:
    """
    VNet: address spaces, subnets, peerings.

    :param vnet:
    :return:
    """

    subnets = [compact({"name": subnet.get("name"), "id": subnet.get("id"),
                        "address_prefix": subnet.get("address_prefix"),
                        "address_prefixes": subnet.get("address_prefixes"),
                        "network_security_group_id": ref_id(subnet.get("network_security_group")),
                        "route_table_id": ref_id(subnet.get("route_table")),
                        "nat_gateway_id": ref_id(subnet.get("nat_gateway")),
                        "service_endpoints": [endpoint.get("service")
                                              for endpoint in subnet.get("service_endpoints") or []],
                        "delegations": [delegation.get("service_name")
                                        for delegation in subnet.get("delegations") or []],
                        "private_endpoint_network_policies": subnet.get("private_endpoint_network_policies"),
                        "ip_configurations_count": len(subnet.get("ip_configurations") or [])})
               for subnet in vnet.get("subnets") or []]
    peerings = [compact({"name": peering.get("name"),
                         "remote_virtual_network_id": ref_id(peering.get("remote_virtual_network")),
                         "peering_state": peering.get("peering_state"),
                         "peering_sync_level": peering.get("peering_sync_level"),
                         "allow_virtual_network_access": peering.get("allow_virtual_network_access"),
                         "allow_forwarded_traffic": peering.get("allow_forwarded_traffic"),
                         "allow_gateway_transit": peering.get("allow_gateway_transit"),
                         "use_remote_gateways": peering.get("use_remote_gateways"),
                         "remote_address_space": (peering.get("remote_address_space") or {}).get("address_prefixes")})
                for peering in vnet.get("virtual_network_peerings") or []]
    return compact({"name": vnet.get("name"), "id": vnet.get("id"), "location": vnet.get("location"),
                    "address_prefixes": (vnet.get("address_space") or {}).get("address_prefixes"),
                    "dns_servers": (vnet.get("dhcp_options") or {}).get("dns_servers"),
                    "subnets": subnets, "peerings": peerings, "tags": vnet.get("tags")})


def summarize_metrics(response: dict[str, Any], max_points: int) -> list[dict[str, Any]]:
    """
    Azure Monitor metrics response to per metric and per time series: dimensions, min/max/avg/last of each
    aggregation and the newest max_points points.

    :param response:
    :param max_points:
    :return:
    """

    ret = []
    for metric in response.get("value") or []:
        metric_dict = {"name": (metric.get("name") or {}).get("value"), "unit": metric.get("unit"),
                       "timeseries": []}
        if metric.get("errorCode") not in [None, "Success"]:
            metric_dict["error"] = metric.get("errorMessage") or metric.get("errorCode")
        for timeseries in metric.get("timeseries") or []:
            data = timeseries.get("data") or []
            series_dict = {"dimensions": {(value.get("name") or {}).get("value"): value.get("value")
                                          for value in timeseries.get("metadatavalues") or []}}
            for aggregation in AGGREGATIONS:
                numbers = [point[aggregation] for point in data if point.get(aggregation) is not None]
                if numbers:
                    series_dict[aggregation] = {"min": min(numbers), "max": max(numbers),
                                                "avg": sum(numbers) / len(numbers), "last": numbers[-1]}
            points = [{key: value for key, value in point.items() if value is not None} for point in data]
            points = [point for point in points if len(point) > 1]
            series_dict["truncated"] = len(points) > max_points
            series_dict["points"] = points[-max_points:] if max_points else []
            metric_dict["timeseries"].append(series_dict)
        ret.append(metric_dict)
    return ret


# pylint: disable= too-many-locals, too-many-statements
def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def azure_api(configuration_name: str | None) -> AzureAPI:
        return AzureAPI(registry.get_configuration(AzureAPIConfigurationPolicy, configuration_name))

    @registry.tool(read_only=True)
    def list_resource_groups(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the Azure resource groups of the configured account: name, location, tags."""
        return [_pick(resource_group, ["name", "location", "tags"])
                for resource_group in azure_api(configuration_name).resource_client.get_all_resource_groups()]

    @registry.tool(read_only=True)
    def list_virtual_machines(resource_group_name: str, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the virtual machines of an Azure resource group: name, location, size, provisioning state, zones."""
        ret = []
        for virtual_machine in azure_api(configuration_name).compute_client.get_all_virtual_machines(resource_group_name):
            vm_dict = _pick(virtual_machine, ["name", "location", "provisioning_state", "zones", "tags"])
            vm_dict["vm_size"] = (virtual_machine.hardware_profile or {}).get("vm_size")
            ret.append(vm_dict)
        return ret

    @registry.tool(read_only=True)
    def list_public_ip_addresses(resource_group_name: str,
                                 configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the public IP addresses of an Azure resource group: name, address, allocation method, attached to."""
        ret = []
        for address in azure_api(configuration_name).network_client.get_all_public_ip_addresses(None, resource_group_name=resource_group_name):
            address_dict = _pick(address, ["name", "ip_address", "public_ip_allocation_method", "location"])
            address_dict["ip_configuration_id"] = (address.ip_configuration or {}).get("id")
            ret.append(address_dict)
        return ret

    # VM and disk

    @registry.tool(read_only=True)
    def get_virtual_machine(resource_group_name: str, name: str,
                            configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get an Azure VM with its instance view: size, zones, power and provisioning state (statuses), VM agent status,
        extension statuses, fault / update domain, maintenance state, OS and data disks (caching, write accelerator,
        managed disk id) with their statuses, NIC ids, boot diagnostics settings.
        """
        vm = azure_api(configuration_name).compute_client.get_virtual_machine_raw(resource_group_name, name)
        instance_view = vm.get("instance_view") or {}
        storage_profile = vm.get("storage_profile") or {}

        def disk_dict(disk):
            return compact({"name": disk.get("name"), "lun": disk.get("lun"), "caching": disk.get("caching"),
                            "disk_size_gb": disk.get("disk_size_gb"),
                            "write_accelerator_enabled": disk.get("write_accelerator_enabled"),
                            "managed_disk_id": (disk.get("managed_disk") or {}).get("id"),
                            "storage_account_type": (disk.get("managed_disk") or {}).get("storage_account_type")})

        return compact({
            "name": vm.get("name"), "id": vm.get("id"), "location": vm.get("location"), "zones": vm.get("zones"),
            "vm_size": (vm.get("hardware_profile") or {}).get("vm_size"),
            "provisioning_state": vm.get("provisioning_state"), "vm_id": vm.get("vm_id"),
            "image_reference": storage_profile.get("image_reference"),
            "os_disk": disk_dict(storage_profile.get("os_disk") or {}),
            "data_disks": [disk_dict(disk) for disk in storage_profile.get("data_disks") or []],
            "network_interface_ids": [ref_id(nic) for nic in
                                      (vm.get("network_profile") or {}).get("network_interfaces") or []],
            "boot_diagnostics": (vm.get("diagnostics_profile") or {}).get("boot_diagnostics"),
            "statuses": instance_view.get("statuses"),
            "platform_fault_domain": instance_view.get("platform_fault_domain"),
            "platform_update_domain": instance_view.get("platform_update_domain"),
            "maintenance_redeploy_status": instance_view.get("maintenance_redeploy_status"),
            "vm_agent": instance_view.get("vm_agent"),
            "extensions": instance_view.get("extensions"),
            "disks": instance_view.get("disks"),
            "vm_health": instance_view.get("vm_health"),
            "assigned_host": instance_view.get("assigned_host"),
            "tags": vm.get("tags")})

    @registry.tool(read_only=True)
    def list_vm_extensions(resource_group_name: str, vm_name: str,
                           configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the extensions of an Azure VM: publisher, type, version, provisioning state, statuses and errors."""
        extensions = azure_api(configuration_name).compute_client.get_all_vm_extensions_raw(resource_group_name,
                                                                                            vm_name)
        return [compact({"name": extension.get("name"), "publisher": extension.get("publisher"),
                         "type": extension.get("type_properties_type"),
                         "version": extension.get("type_handler_version"),
                         "auto_upgrade_minor_version": extension.get("auto_upgrade_minor_version"),
                         "provisioning_state": extension.get("provisioning_state"),
                         "statuses": (extension.get("instance_view") or {}).get("statuses"),
                         "substatuses": (extension.get("instance_view") or {}).get("substatuses")})
                for extension in extensions]

    def disk_summary(disk: dict[str, Any]) -> dict[str, Any]:
        return compact({"name": disk.get("name"), "id": disk.get("id"), "location": disk.get("location"),
                        "zones": disk.get("zones"), "sku": (disk.get("sku") or {}).get("name"),
                        "tier": disk.get("tier"), "disk_size_gb": disk.get("disk_size_gb"),
                        "disk_iops_read_write": disk.get("disk_iops_read_write"),
                        "disk_m_bps_read_write": disk.get("disk_m_bps_read_write"),
                        "disk_iops_read_only": disk.get("disk_iops_read_only"),
                        "disk_m_bps_read_only": disk.get("disk_m_bps_read_only"),
                        "bursting_enabled": disk.get("bursting_enabled"),
                        "bursting_enabled_time": disk.get("bursting_enabled_time"),
                        "max_shares": disk.get("max_shares"), "disk_state": disk.get("disk_state"),
                        "managed_by": disk.get("managed_by"), "os_type": disk.get("os_type"),
                        "provisioning_state": disk.get("provisioning_state"),
                        "time_created": disk.get("time_created"), "tags": disk.get("tags")})

    @registry.tool(read_only=True)
    def list_disks(resource_group_name: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure managed disks: SKU, tier, size, provisioned IOPS and MB/s, bursting, state (Attached/Unattached),
        managed by (the VM id). Empty resource_group_name - the whole subscription.
        """
        return [disk_summary(disk) for disk in
                azure_api(configuration_name).compute_client.get_all_disks_raw(resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_disk(resource_group_name: str, name: str, configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure managed disk: SKU, tier, size, provisioned IOPS and MB/s, bursting, state, managed by."""
        return disk_summary(azure_api(configuration_name).compute_client.get_disk_raw(resource_group_name, name))

    @registry.tool(read_only=True)
    def get_vm_size_limits(location: str, vm_size: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get the limits of an Azure VM size in a region from the resource SKUs API: vCPUs, memory, max data disks,
        cached (CombinedTempDiskAndCached*) and uncached (UncachedDisk*) disk IOPS and bytes/s, max NICs,
        accelerated networking, premium IO, zone/region restrictions. location e.g. "westus2", vm_size e.g.
        "Standard_D4s_v5". The network bandwidth limit is not in the API, see the size's documentation.
        """
        return azure_api(configuration_name).compute_client.get_vm_size_capabilities(location, vm_size)

    @registry.tool(read_only=True)
    def get_boot_diagnostics(resource_group_name: str, vm_name: str, serial_log_tail_lines: int = 100,
                             configuration_name: str | None = None) -> dict[str, Any]:
        """
        Get an Azure VM's boot diagnostics: read-only SAS URIs (valid 60 minutes) of the serial console log and the
        screenshot, and the last serial_log_tail_lines lines of the serial log (0 - URIs only).
        Azure runs it as a POST, it changes nothing. Boot diagnostics must be enabled on the VM.
        """
        return azure_api(configuration_name).compute_client.get_boot_diagnostics(
            resource_group_name, vm_name, serial_log_tail_lines=serial_log_tail_lines)

    # Platform and history

    @registry.tool(read_only=True)
    def get_resource_health(resource_id: str, history: bool = False,
                            configuration_name: str | None = None) -> Any:
        """
        Get the Resource Health of an Azure resource (full ARM id): availability state (Available / Unavailable /
        Degraded / Unknown), summary, reason (e.g. platform initiated, host failure, maintenance), reason
        type, occurred / reported time, recommended actions. history=True - the status history (up to 30 days).
        """
        response = azure_api(configuration_name).arm_rest_client.get_resource_health(resource_id, history=history)

        def status_dict(status):
            properties = status.get("properties") or {}
            return compact({key: properties.get(key) for key in [
                "availabilityState", "title", "summary", "detailedStatus", "reasonType", "reasonChronicity",
                "context", "category", "occuredTime", "occurredTime", "reportedTime", "resolutionETA",
                "rootCauseAttributionTime", "healthEventType", "healthEventCause", "healthEventCategory",
                "recommendedActions"]})

        if isinstance(response, list):
            return [status_dict(status) for status in response]
        return status_dict(response)

    @registry.tool(read_only=True)
    def list_service_health_events(query_start_time: str | None = None, event_type: str = "",
                                   active_only: bool = False,
                                   configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure Service Health events of the subscription: service issues, planned maintenance, health and
        security advisories. Per event: title, type, status, level, impact start / mitigation / last update time,
        impacted services and regions, summary. query_start_time: ISO 8601, default 30 days ago.
        event_type: ServiceIssue, PlannedMaintenance, HealthAdvisory, SecurityAdvisory, empty - all.
        """
        event_filter = f"properties/eventType eq '{event_type}'" if event_type else None
        events = azure_api(configuration_name).arm_rest_client.get_service_health_events(
            query_start_time=query_start_time, event_filter=event_filter)
        ret = []
        for event in events:
            properties = event.get("properties") or {}
            if active_only and properties.get("status") != "Active":
                continue
            summary = properties.get("summary") or ""
            ret.append(compact({
                "name": event.get("name"), "title": properties.get("title"),
                "event_type": properties.get("eventType"), "status": properties.get("status"),
                "level": properties.get("level"), "impact_start_time": properties.get("impactStartTime"),
                "impact_mitigation_time": properties.get("impactMitigationTime"),
                "last_update_time": properties.get("lastUpdateTime"),
                "impact": [{"service": impact.get("impactedService"),
                            "regions": [region.get("impactedRegion") for region in impact.get("impactedRegions") or []]}
                           for impact in properties.get("impact") or []],
                "summary": summary[:2000]}))
        return ret

    @registry.tool(read_only=True)
    def list_activity_log(start_time: str | None = None, end_time: str | None = None, resource_id: str = "",
                          resource_group_name: str = "", max_items: int = 200,
                          configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure Activity Log (control plane) events, newest first, to see what changed: time, operation,
        status, sub status, caller, level, resource id, category. start_time / end_time: ISO 8601, default the last
        24 hours (max 90 days back). Filter by resource_id (full ARM id) or resource_group_name.
        """
        events = azure_api(configuration_name).arm_rest_client.get_activity_log(
            start_time=start_time, end_time=end_time, resource_id=resource_id or None,
            resource_group_name=resource_group_name or None, max_items=max_items)
        return [compact({"event_timestamp": event.get("eventTimestamp"),
                         "operation": (event.get("operationName") or {}).get("localizedValue"),
                         "status": (event.get("status") or {}).get("localizedValue"),
                         "sub_status": (event.get("subStatus") or {}).get("localizedValue"),
                         "category": (event.get("category") or {}).get("value"),
                         "level": event.get("level"), "caller": event.get("caller"),
                         "resource_id": event.get("resourceId"),
                         "correlation_id": event.get("correlationId"),
                         "description": event.get("description"),
                         "status_message": ((event.get("properties") or {}).get("statusMessage") or "")[:1000]})
                for event in events]

    # Metrics and logs

    @registry.tool(read_only=True)
    def get_metrics(resource_id: str, metric_names: list[str], start_time: str | None = None,
                    end_time: str | None = None, interval: str = "PT5M", aggregation: str = "Average,Maximum",
                    dimension_filter: str = "", max_points: int = 60,
                    configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get Azure Monitor metrics of a resource (full ARM id). Per metric and time series: unit, dimensions,
        min/max/avg/last of each aggregation and the newest max_points points.
        metric_names: up to 20, e.g. for a VM: "Disk Read Operations/Sec", "Disk Write Operations/Sec",
        "VM Cached IOPS Consumed Percentage", "VM Uncached IOPS Consumed Percentage",
        "VM Cached Bandwidth Consumed Percentage", "VM Uncached Bandwidth Consumed Percentage",
        "Data Disk Latency", "Data Disk Queue Depth", "Data Disk IOPS Consumed Percentage",
        "Network In Total", "Network Out Total", "Percentage CPU". Use list_metric_definitions for the names.
        start_time / end_time: ISO 8601, default the last hour. interval: PT1M, PT5M, PT1H...
        aggregation: comma separated Average, Maximum, Minimum, Total, Count.
        dimension_filter: split / filter by dimension, e.g. "LUN eq '*'" per data disk.
        """
        response = azure_api(configuration_name).arm_rest_client.get_metrics(
            resource_id, metric_names, start_time=start_time, end_time=end_time, interval=interval,
            aggregation=aggregation, metric_filter=dimension_filter or None)
        return summarize_metrics(response, max_points)

    @registry.tool(read_only=True)
    def list_metric_definitions(resource_id: str, name_contains: str = "",
                                configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure Monitor metrics a resource (full ARM id) exposes: name, unit, primary aggregation, supported
        aggregations, dimensions, namespace. name_contains: case insensitive substring filter.
        """
        definitions = azure_api(configuration_name).arm_rest_client.get_metric_definitions(resource_id)
        ret = []
        for definition in definitions:
            name = (definition.get("name") or {}).get("value") or ""
            if name_contains.lower() not in name.lower():
                continue
            ret.append(compact({"name": name, "unit": definition.get("unit"),
                                "namespace": definition.get("namespace"),
                                "primary_aggregation": definition.get("primaryAggregationType"),
                                "aggregations": definition.get("supportedAggregationTypes"),
                                "dimensions": [(dimension.get("value") if isinstance(dimension, dict) else dimension)
                                               for dimension in definition.get("dimensions") or []]}))
        return ret

    @registry.tool(read_only=True)
    def run_log_analytics_query(workspace_id: str, query: str, timespan: str = "PT1H", max_rows: int = 200,
                                configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Run a read-only KQL query against a Log Analytics workspace (the query endpoint only, no workspace or
        ingestion calls). workspace_id: the workspace (customer) id GUID. timespan: ISO 8601 duration, e.g. PT1H,
        P1D, or start/end interval. Returns per table the columns, the row count and the first max_rows rows.
        Azure runs it as a POST, it changes nothing.
        """
        response = azure_api(configuration_name).arm_rest_client.query_log_analytics(workspace_id, query,
                                                                                     timespan=timespan or None)
        ret = []
        for table in response.get("tables") or []:
            rows = table.get("rows") or []
            ret.append({"name": table.get("name"),
                        "columns": [column.get("name") for column in table.get("columns") or []],
                        "row_count": len(rows), "truncated": len(rows) > max_rows, "rows": rows[:max_rows]})
        return ret

    # Network configuration

    def network_client(configuration_name: str | None) -> Any:
        return azure_api(configuration_name).network_client

    @registry.tool(read_only=True)
    def list_network_interfaces(resource_group_name: str = "",
                                configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure NICs: IPs, accelerated networking, IP forwarding, subnet, NSG, attached VM, load balancer
        pools. Empty resource_group_name - the whole subscription.
        """
        return [summarize_network_interface(nic) for nic in
                network_client(configuration_name).get_all_raw("network_interfaces", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_network_interface(resource_group_name: str, name: str,
                              configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure NIC: IPs, accelerated networking, IP forwarding, subnet, NSG, attached VM, LB pools."""
        return summarize_network_interface(
            network_client(configuration_name).get_raw("network_interfaces", resource_group_name, name))

    @registry.tool(read_only=True)
    def list_network_security_groups(resource_group_name: str = "",
                                     configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure NSGs with their rules (sorted by direction and priority, default rules included) and the
        subnets / NICs they are attached to. Empty resource_group_name - the whole subscription.
        """
        return [summarize_network_security_group(nsg) for nsg in
                network_client(configuration_name).get_all_raw("network_security_groups", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_network_security_group(resource_group_name: str, name: str,
                                   configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure NSG: rules, default rules, attached subnets and NICs, flow logs."""
        return summarize_network_security_group(
            network_client(configuration_name).get_raw("network_security_groups", resource_group_name, name))

    def summarize_route_table(route_table: dict[str, Any]) -> dict[str, Any]:
        return compact({"name": route_table.get("name"), "id": route_table.get("id"),
                        "location": route_table.get("location"),
                        "disable_bgp_route_propagation": route_table.get("disable_bgp_route_propagation"),
                        "routes": [compact({key: route.get(key) for key in
                                            ["name", "address_prefix", "next_hop_type", "next_hop_ip_address"]})
                                   for route in route_table.get("routes") or []],
                        "subnet_ids": [ref_id(subnet) for subnet in route_table.get("subnets") or []]})

    @registry.tool(read_only=True)
    def list_route_tables(resource_group_name: str = "",
                          configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure route tables (UDRs): routes, BGP propagation, attached subnets.
        Empty resource_group_name - the whole subscription.
        """
        return [summarize_route_table(route_table) for route_table in
                network_client(configuration_name).get_all_raw("route_tables", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_route_table(resource_group_name: str, name: str, configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure route table (UDRs): routes, BGP propagation, attached subnets."""
        return summarize_route_table(network_client(configuration_name).get_raw("route_tables", resource_group_name,
                                                                                name))

    @registry.tool(read_only=True)
    def list_virtual_networks(resource_group_name: str = "",
                              configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure VNets: address spaces, DNS servers, subnets (prefix, NSG, route table, NAT gateway) and
        peerings (state, sync level, flags). Empty resource_group_name - the whole subscription.
        """
        return [summarize_virtual_network(vnet) for vnet in
                network_client(configuration_name).get_all_raw("virtual_networks", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_virtual_network(resource_group_name: str, name: str,
                            configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure VNet: address spaces, DNS servers, subnets and peerings."""
        return summarize_virtual_network(
            network_client(configuration_name).get_raw("virtual_networks", resource_group_name, name))

    def summarize_load_balancer(load_balancer: dict[str, Any]) -> dict[str, Any]:
        return compact({
            "name": load_balancer.get("name"), "id": load_balancer.get("id"),
            "location": load_balancer.get("location"), "sku": (load_balancer.get("sku") or {}).get("name"),
            "frontend_ip_configurations": [compact({
                "name": frontend.get("name"), "private_ip_address": frontend.get("private_ip_address"),
                "public_ip_address_id": ref_id(frontend.get("public_ip_address")),
                "subnet_id": ref_id(frontend.get("subnet"))})
                for frontend in load_balancer.get("frontend_ip_configurations") or []],
            "backend_address_pools": [compact({
                "name": pool.get("name"), "id": pool.get("id"),
                "backend_ip_configuration_ids": [ref_id(config) for config in
                                                 pool.get("backend_ip_configurations") or []],
                "load_balancer_backend_addresses": [compact({
                    "name": address.get("name"), "ip_address": address.get("ip_address"),
                    "network_interface_ip_configuration_id": ref_id(
                        address.get("network_interface_ip_configuration"))})
                    for address in pool.get("load_balancer_backend_addresses") or []]})
                for pool in load_balancer.get("backend_address_pools") or []],
            "load_balancing_rules": [compact({**{key: rule.get(key) for key in [
                "name", "protocol", "frontend_port", "backend_port", "idle_timeout_in_minutes", "enable_floating_ip",
                "load_distribution", "disable_outbound_snat"]}, "probe_id": ref_id(rule.get("probe"))})
                for rule in load_balancer.get("load_balancing_rules") or []],
            "probes": [compact({key: probe.get(key) for key in [
                "name", "protocol", "port", "request_path", "interval_in_seconds", "number_of_probes",
                "probe_threshold"]}) for probe in load_balancer.get("probes") or []],
            "inbound_nat_rules": [compact({key: rule.get(key) for key in [
                "name", "protocol", "frontend_port", "backend_port"]})
                for rule in load_balancer.get("inbound_nat_rules") or []],
            "outbound_rules": [compact({key: rule.get(key) for key in [
                "name", "protocol", "allocated_outbound_ports", "idle_timeout_in_minutes"]})
                for rule in load_balancer.get("outbound_rules") or []]})

    @registry.tool(read_only=True)
    def list_load_balancers(resource_group_name: str = "",
                            configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure load balancers: SKU, frontends, backend pools, rules, probes, NAT and outbound rules.
        Empty resource_group_name - the whole subscription.
        """
        return [summarize_load_balancer(load_balancer) for load_balancer in
                network_client(configuration_name).get_all_raw("load_balancers", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_load_balancer(resource_group_name: str, name: str,
                          configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure load balancer: SKU, frontends, backend pools, rules, probes, NAT and outbound rules."""
        return summarize_load_balancer(
            network_client(configuration_name).get_raw("load_balancers", resource_group_name, name))

    def summarize_application_gateway(gateway: dict[str, Any]) -> dict[str, Any]:
        return compact({
            "name": gateway.get("name"), "id": gateway.get("id"), "location": gateway.get("location"),
            "sku": gateway.get("sku"), "operational_state": gateway.get("operational_state"),
            "provisioning_state": gateway.get("provisioning_state"),
            "frontend_ip_configurations": [compact({
                "name": frontend.get("name"), "private_ip_address": frontend.get("private_ip_address"),
                "public_ip_address_id": ref_id(frontend.get("public_ip_address"))})
                for frontend in gateway.get("frontend_ip_configurations") or []],
            "frontend_ports": [compact({"name": port.get("name"), "port": port.get("port")})
                               for port in gateway.get("frontend_ports") or []],
            "http_listeners": [compact({"name": listener.get("name"), "protocol": listener.get("protocol"),
                                        "host_name": listener.get("host_name"),
                                        "host_names": listener.get("host_names")})
                               for listener in gateway.get("http_listeners") or []],
            "backend_address_pools": [compact({
                "name": pool.get("name"), "backend_addresses": pool.get("backend_addresses"),
                "backend_ip_configuration_ids": [ref_id(config) for config in
                                                 pool.get("backend_ip_configurations") or []]})
                for pool in gateway.get("backend_address_pools") or []],
            "backend_http_settings": [compact({**{key: setting.get(key) for key in [
                "name", "port", "protocol", "cookie_based_affinity", "request_timeout", "host_name",
                "pick_host_name_from_backend_address", "path"]}, "probe_id": ref_id(setting.get("probe"))})
                for setting in gateway.get("backend_http_settings_collection") or []],
            "request_routing_rules": [compact({
                "name": rule.get("name"), "rule_type": rule.get("rule_type"), "priority": rule.get("priority"),
                "http_listener_id": ref_id(rule.get("http_listener")),
                "backend_address_pool_id": ref_id(rule.get("backend_address_pool")),
                "backend_http_settings_id": ref_id(rule.get("backend_http_settings"))})
                for rule in gateway.get("request_routing_rules") or []],
            "probes": [compact({key: probe.get(key) for key in [
                "name", "protocol", "host", "path", "interval", "timeout", "unhealthy_threshold",
                "pick_host_name_from_backend_http_settings", "match"]}) for probe in gateway.get("probes") or []]})

    @registry.tool(read_only=True)
    def list_application_gateways(resource_group_name: str = "",
                                  configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure application gateways: SKU, operational state, frontends, listeners, backend pools,
        HTTP settings, routing rules, probes. Empty resource_group_name - the whole subscription.
        """
        return [summarize_application_gateway(gateway) for gateway in
                network_client(configuration_name).get_all_raw("application_gateways", resource_group_name or None)]

    @registry.tool(read_only=True)
    def get_application_gateway(resource_group_name: str, name: str,
                                configuration_name: str | None = None) -> dict[str, Any]:
        """Get an Azure application gateway: frontends, listeners, backend pools, HTTP settings, rules, probes."""
        return summarize_application_gateway(
            network_client(configuration_name).get_raw("application_gateways", resource_group_name, name))

    @registry.tool(read_only=True)
    def list_nat_gateways(resource_group_name: str = "",
                          configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure NAT gateways: SKU, idle timeout, public IPs / prefixes, subnets.
        Empty resource_group_name - the whole subscription.
        """
        return [compact({"name": gateway.get("name"), "id": gateway.get("id"), "location": gateway.get("location"),
                         "sku": (gateway.get("sku") or {}).get("name"), "zones": gateway.get("zones"),
                         "idle_timeout_in_minutes": gateway.get("idle_timeout_in_minutes"),
                         "public_ip_address_ids": [ref_id(address) for address in
                                                   gateway.get("public_ip_addresses") or []],
                         "public_ip_prefix_ids": [ref_id(prefix) for prefix in gateway.get("public_ip_prefixes") or []],
                         "subnet_ids": [ref_id(subnet) for subnet in gateway.get("subnets") or []]})
                for gateway in network_client(configuration_name).get_all_raw("nat_gateways",
                                                                              resource_group_name or None)]

    @registry.tool(read_only=True)
    def list_private_endpoints(resource_group_name: str = "",
                               configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure private endpoints: subnet, target resource and group ids, connection state, NIC ids, the
        private IPs and FQDNs. Empty resource_group_name - the whole subscription.
        """
        ret = []
        for endpoint in network_client(configuration_name).get_all_raw("private_endpoints", resource_group_name or None):
            connections = (endpoint.get("private_link_service_connections") or []) + \
                          (endpoint.get("manual_private_link_service_connections") or [])
            ret.append(compact({
                "name": endpoint.get("name"), "id": endpoint.get("id"), "location": endpoint.get("location"),
                "subnet_id": ref_id(endpoint.get("subnet")),
                "network_interface_ids": [ref_id(nic) for nic in endpoint.get("network_interfaces") or []],
                "connections": [compact({
                    "name": connection.get("name"),
                    "private_link_service_id": connection.get("private_link_service_id"),
                    "group_ids": connection.get("group_ids"),
                    "state": (connection.get("private_link_service_connection_state") or {}).get("status"),
                    "description": (connection.get("private_link_service_connection_state") or {}).get("description")})
                    for connection in connections],
                "custom_dns_configs": endpoint.get("custom_dns_configs"),
                "ip_configurations": endpoint.get("ip_configurations")}))
        return ret

    @registry.tool(read_only=True)
    def list_private_dns_zones(resource_group_name: str = "", include_virtual_network_links: bool = True,
                               configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Azure Private DNS zones: name, resource group, record sets count and the linked VNets
        (registration enabled, link state). Empty resource_group_name - the whole subscription.
        """
        client = azure_api(configuration_name).arm_rest_client
        ret = []
        for zone in client.get_dns_zones(resource_group_name or None, private=True):
            properties = zone.get("properties") or {}
            zone_resource_group_name = zone["id"].split("/")[4]
            zone_dict = {"name": zone.get("name"), "id": zone.get("id"), "resource_group_name": zone_resource_group_name,
                         "number_of_record_sets": properties.get("numberOfRecordSets"),
                         "provisioning_state": properties.get("provisioningState")}
            if include_virtual_network_links:
                zone_dict["virtual_network_links"] = [compact({
                    "name": link.get("name"),
                    "virtual_network_id": ref_id((link.get("properties") or {}).get("virtualNetwork")),
                    "registration_enabled": (link.get("properties") or {}).get("registrationEnabled"),
                    "link_state": (link.get("properties") or {}).get("virtualNetworkLinkState")})
                    for link in client.get_private_dns_zone_virtual_network_links(zone_resource_group_name,
                                                                                  zone.get("name"))]
            ret.append(compact(zone_dict))
        return ret

    @registry.tool(read_only=True)
    def list_dns_records(resource_group_name: str, zone_name: str, private: bool = True, name_contains: str = "",
                         configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the record sets of an Azure DNS zone: name, type, FQDN, TTL and the records (A, AAAA, CNAME, MX, PTR,
        SOA, SRV, TXT). private: Private DNS zone, else public DNS zone. name_contains: substring filter.
        """
        records = azure_api(configuration_name).arm_rest_client.get_dns_records(resource_group_name, zone_name,
                                                                                private=private)
        ret = []
        for record in records:
            if name_contains not in (record.get("name") or ""):
                continue
            properties = record.get("properties") or {}
            ret.append(compact({"name": record.get("name"), "type": (record.get("type") or "").split("/")[-1],
                                "fqdn": properties.get("fqdn"), "ttl": properties.get("ttl"),
                                "records": {key: value for key, value in properties.items()
                                            if key.endswith("Records") or key.endswith("Record")}}))
        return ret

    def summarize_flow_log(flow_log: dict[str, Any]) -> dict[str, Any]:
        analytics = ((flow_log.get("flow_analytics_configuration") or {})
                     .get("network_watcher_flow_analytics_configuration") or {})
        return compact({"name": flow_log.get("name"), "id": flow_log.get("id"), "location": flow_log.get("location"),
                        "enabled": flow_log.get("enabled"), "target_resource_id": flow_log.get("target_resource_id"),
                        "storage_id": flow_log.get("storage_id"), "format": flow_log.get("format"),
                        "retention_policy": flow_log.get("retention_policy"),
                        "traffic_analytics": compact({
                            "enabled": analytics.get("enabled"),
                            "workspace_id": analytics.get("workspace_id"),
                            "workspace_resource_id": analytics.get("workspace_resource_id"),
                            "interval_in_minutes": analytics.get("traffic_analytics_interval")}),
                        "provisioning_state": flow_log.get("provisioning_state")})

    @registry.tool(read_only=True)
    def list_flow_logs(configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the NSG / VNet flow logs configured in the subscription's network watchers: target, enabled, storage
        account, format, retention, traffic analytics workspace. Configuration only, not the flow data.
        """
        return [summarize_flow_log(flow_log) for flow_log in network_client(configuration_name).get_all_flow_logs()]

    @registry.tool(read_only=True)
    def get_flow_log_status(target_resource_id: str, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Is flow logging configured for an NSG or VNet (full ARM id), and where does it write.
        Returns configured=False if no flow log targets it.
        """
        flow_logs = [summarize_flow_log(flow_log) for flow_log in network_client(configuration_name).get_all_flow_logs()
                     if (flow_log.get("target_resource_id") or "").lower() == target_resource_id.lower()]
        return {"target_resource_id": target_resource_id, "configured": bool(flow_logs), "flow_logs": flow_logs}

    # Read only in effect, but Azure implements them as POST operations.

    @registry.tool(read_only=True)
    def get_effective_security_rules(resource_group_name: str, network_interface_name: str,
                                     configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get the NSG rules in effect on an Azure NIC: the NIC and subnet NSGs combined, with the expanded address
        prefixes. The NIC must be attached to a running VM. Azure runs it as a POST job, it changes nothing.
        """
        groups = network_client(configuration_name).get_effective_network_security_groups(resource_group_name,
                                                                                           network_interface_name)
        return [compact({
            "network_security_group_id": ref_id(group.get("network_security_group")),
            "association": group.get("association"),
            "effective_security_rules": [compact({key: rule.get(key) for key in [
                "name", "priority", "direction", "access", "protocol", "source_address_prefix",
                "source_address_prefixes", "expanded_source_address_prefix", "source_port_range",
                "source_port_ranges", "destination_address_prefix", "destination_address_prefixes",
                "expanded_destination_address_prefix", "destination_port_range", "destination_port_ranges"]})
                for rule in group.get("effective_security_rules") or []]})
            for group in groups]

    @registry.tool(read_only=True)
    def get_effective_routes(resource_group_name: str, network_interface_name: str,
                             configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get the routes in effect on an Azure NIC after UDRs and BGP: source (Default / User / VirtualNetworkGateway),
        state, address prefixes, next hop type and IPs. The NIC must be attached to a running VM.
        Azure runs it as a POST job, it changes nothing.
        """
        return [compact(route) for route in
                network_client(configuration_name).get_effective_route_table(resource_group_name,
                                                                             network_interface_name)]

    @registry.tool(read_only=True)
    def verify_ip_flow(location: str, vm_id: str, direction: str, protocol: str, local_ip_address: str,
                       local_port: str, remote_ip_address: str, remote_port: str, network_interface_id: str = "",
                       configuration_name: str | None = None) -> dict[str, Any]:
        """
        Network Watcher IP flow verify: would a packet to / from an Azure VM be allowed, and by which NSG rule.
        location: the VM region. vm_id: full ARM id. direction: Inbound / Outbound. protocol: TCP / UDP.
        local_*: the VM side. Ports: a number, or "*" for the remote port. network_interface_id: needed when the
        VM has several NICs. Azure runs it as a POST job, it changes nothing.
        """
        return network_client(configuration_name).verify_ip_flow(
            location, vm_id, direction, protocol, local_ip_address, local_port, remote_ip_address, remote_port,
            network_interface_id=network_interface_id or None)

    @registry.tool(read_only=True)
    def get_next_hop(location: str, vm_id: str, source_ip_address: str, destination_ip_address: str,
                     network_interface_id: str = "", configuration_name: str | None = None) -> dict[str, Any]:
        """
        Network Watcher next hop: the next hop type and IP and the route table of a packet from an Azure VM to a
        destination. location: the VM region. vm_id: full ARM id. source_ip_address: the VM IP.
        Azure runs it as a POST job, it changes nothing.
        """
        return network_client(configuration_name).get_next_hop(location, vm_id, source_ip_address,
                                                               destination_ip_address,
                                                               network_interface_id=network_interface_id or None)

    @registry.tool(read_only=True)
    def get_load_balancer_backend_health(load_balancer_id: str, start_time: str | None = None,
                                         end_time: str | None = None, interval: str = "PT5M",
                                         configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get the health probe status of a Standard Azure load balancer (full ARM id) per backend IP and port: the
        "DipAvailability" metric, 100 - all probes succeed, 0 - all fail. Azure has no other API for it.
        start_time / end_time: ISO 8601, default the last hour.
        """
        response = azure_api(configuration_name).arm_rest_client.get_metrics(
            load_balancer_id, ["DipAvailability"], start_time=start_time, end_time=end_time, interval=interval,
            aggregation="Average,Minimum", metric_filter="BackendIPAddress eq '*' and BackendPort eq '*'")
        ret = []
        for metric in summarize_metrics(response, max_points=0):
            for series in metric["timeseries"]:
                ret.append({"backend": series["dimensions"],
                            "average": (series.get("average") or {}).get("avg"),
                            "last": (series.get("average") or {}).get("last"),
                            "minimum": (series.get("minimum") or {}).get("min")})
        return ret

    @registry.tool(read_only=True)
    def get_application_gateway_backend_health(resource_group_name: str, name: str,
                                               configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get an Azure application gateway's backend health: per backend pool and HTTP setting, each server's
        address, health (Healthy / Unhealthy / Unknown) and probe log. Azure runs it as a POST job, it changes nothing.
        """
        health = network_client(configuration_name).get_application_gateway_backend_health(resource_group_name, name)
        ret = []
        for pool in health.get("backend_address_pools") or []:
            for settings in pool.get("backend_http_settings_collection") or []:
                ret.append({"backend_address_pool_id": ref_id(pool.get("backend_address_pool")),
                            "backend_http_settings_id": ref_id(settings.get("backend_http_settings")),
                            "servers": [compact({"address": server.get("address"), "health": server.get("health"),
                                                 "health_probe_log": server.get("health_probe_log")})
                                        for server in settings.get("servers") or []]})
        return ret
