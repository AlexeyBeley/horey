"""
AWS EC2 VPC flow log representation.
"""

from horey.aws_api.aws_services_entities.aws_object import AwsObject


# pylint: disable= too-many-instance-attributes
class VPCFlowLog(AwsObject):
    """
    VPC flow log: captures the IP traffic of a VPC, subnet, network interface or transit gateway (attachment).
    """

    # Resource id prefix to the create_flow_logs ResourceType. The longest prefix is checked first.
    RESOURCE_TYPES_BY_ID_PREFIX: dict[str, str] = {
        "tgw-attach-": "TransitGatewayAttachment",
        "tgw-": "TransitGateway",
        "subnet-": "Subnet",
        "vpc-": "VPC",
        "eni-": "NetworkInterface",
    }

    def __init__(self, dict_src, from_cache=False):
        super().__init__(dict_src)
        self.resource_id = None
        self.resource_type = None
        self.traffic_type = None
        self.log_destination_type = None
        self.log_destination = None
        self.log_group_name = None
        self.deliver_logs_permission_arn = None
        self.deliver_cross_account_role = None
        self.log_format = None
        self.max_aggregation_interval = None
        self.destination_options = None
        self.flow_log_status = None
        self.deliver_logs_status = None

        if from_cache:
            self._init_object_from_cache(dict_src)
            return

        self.update_from_raw_response(dict_src)

    def _init_object_from_cache(self, dict_src):
        """
        Init from cache
        :param dict_src:
        :return:
        """
        options = {}
        self._init_from_cache(dict_src, options)

    def update_from_raw_response(self, dict_src):
        """
        Update from describe_flow_logs response item.

        :param dict_src:
        :return:
        """

        init_options = {
            "FlowLogId": lambda x, y: self.init_default_attr(x, y, formatted_name="id"),
            "CreationTime": self.init_default_attr,
            "DeliverLogsErrorMessage": self.init_default_attr,
            "DeliverLogsPermissionArn": self.init_default_attr,
            "DeliverCrossAccountRole": self.init_default_attr,
            "DeliverLogsStatus": self.init_default_attr,
            "FlowLogStatus": self.init_default_attr,
            "LogGroupName": self.init_default_attr,
            "ResourceId": self.init_default_attr,
            "TrafficType": self.init_default_attr,
            "LogDestinationType": self.init_default_attr,
            "LogDestination": self.init_default_attr,
            "LogFormat": self.init_default_attr,
            "Tags": self.init_default_attr,
            "MaxAggregationInterval": self.init_default_attr,
            "DestinationOptions": self.init_default_attr,
        }

        self.init_attrs(dict_src, init_options)

    def get_resource_type(self):
        """
        Explicit resource_type, or deduced from the resource_id prefix.

        :return:
        """

        if self.resource_type is not None:
            return self.resource_type

        if self.resource_id is None:
            raise ValueError("Flow log resource_id is not set")

        for prefix, resource_type in self.RESOURCE_TYPES_BY_ID_PREFIX.items():
            if self.resource_id.startswith(prefix):
                return resource_type

        raise ValueError(f"Can not deduce the flow log resource type from resource_id: {self.resource_id}, "
                         f"set resource_type explicitly")

    def generate_create_request(self):
        """
        create_flow_logs request for a single resource.

        :return:
        """

        request = {"ResourceIds": [self.resource_id],
                   "ResourceType": self.get_resource_type(),
                   "TrafficType": self.traffic_type}

        optional_attributes = {
            "LogDestinationType": self.log_destination_type,
            "LogDestination": self.log_destination,
            "DeliverLogsPermissionArn": self.deliver_logs_permission_arn,
            "DeliverCrossAccountRole": self.deliver_cross_account_role,
            "LogFormat": self.log_format,
            "MaxAggregationInterval": self.max_aggregation_interval,
            "DestinationOptions": self.destination_options,
        }
        # LogGroupName is the deprecated alternative of LogDestination for cloud-watch-logs.
        if self.log_destination is None:
            optional_attributes["LogGroupName"] = self.log_group_name

        request.update({key: value for key, value in optional_attributes.items() if value is not None})

        if self.tags:
            request["TagSpecifications"] = [{"ResourceType": "vpc-flow-log", "Tags": self.tags}]

        return request

    def generate_dispose_request(self):
        """
        delete_flow_logs request.

        :return:
        """

        return {"FlowLogIds": [self.id]}

    def generate_get_integration_template_request(self, config_delivery_s3_destination_arn,
                                                  integration_result_s3_destination_arn,
                                                  partition_load_frequency="none",
                                                  partition_start_date=None,
                                                  partition_end_date=None):
        """
        get_flow_logs_integration_template request: CloudFormation template integrating the flow log
        (S3 destination only) with Amazon Athena.

        :param config_delivery_s3_destination_arn: S3 location the template is written to.
        :param integration_result_s3_destination_arn: S3 location of the Athena query results.
        :param partition_load_frequency: none | daily | weekly | monthly
        :param partition_start_date: datetime, with daily/weekly/monthly
        :param partition_end_date: datetime, with daily/weekly/monthly
        :return:
        """

        athena_integration = {"IntegrationResultS3DestinationArn": integration_result_s3_destination_arn,
                              "PartitionLoadFrequency": partition_load_frequency}
        if partition_start_date is not None:
            athena_integration["PartitionStartDate"] = partition_start_date
        if partition_end_date is not None:
            athena_integration["PartitionEndDate"] = partition_end_date

        return {"FlowLogId": self.id,
                "ConfigDeliveryS3DestinationArn": config_delivery_s3_destination_arn,
                "IntegrateServices": {"AthenaIntegrations": [athena_integration]}}

    def is_same_configuration(self, other):
        """
        Same resource, traffic and destination: such a flow log already exists, AWS refuses a duplicate.

        :param other: VPCFlowLog
        :return:
        """

        return (self.resource_id == other.resource_id
                and self.traffic_type == other.traffic_type
                and (self.log_destination_type or "cloud-watch-logs") == (other.log_destination_type or "cloud-watch-logs")
                and (self.log_destination is None or self.log_destination == other.log_destination)
                and (self.log_group_name is None or self.log_group_name == other.log_group_name))

    @property
    def name(self):
        """
        Tag based.

        :return:
        """
        return self.get_tagname(ignore_missing_tag=True)

    @name.setter
    def name(self, value):
        """
        Set the value.

        :param value:
        :return:
        """

        if value is None:
            return
        raise NotImplementedError(value)
