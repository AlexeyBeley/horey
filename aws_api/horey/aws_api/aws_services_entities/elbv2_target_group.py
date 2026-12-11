"""
AWS ELB V2 target group
"""

from horey.aws_api.aws_services_entities.aws_object import AwsObject
from horey.h_logger import get_logger

logger = get_logger()


# pylint: disable=too-many-instance-attributes
class ELBV2TargetGroup(AwsObject):
    """
    Class representing AWS ELB V2 target group
    """

    def __init__(self, dict_src, from_cache=False):
        super().__init__(dict_src)

        self.health_check_path = None
        self.target_health = None
        self.targets = None
        # [{"Key": "string", "Value": "string"}]
        self.attributes = None

        self.protocol = None
        self.port = None
        self.vpc_id = None

        self.health_check_protocol = None
        self.health_check_port = None

        self.health_check_enabled = None
        self.health_check_interval_seconds = None
        self.health_check_timeout_seconds = None
        self.healthy_threshold_count = None
        self.unhealthy_threshold_count = None
        self.target_type = None
        self.matcher = None
        self.request_key_to_attribute_mapping = {"TargetGroupArn": "arn", "TargetGroupName": "name"}

        if from_cache:
            self._init_object_from_cache(dict_src)
            return

        self.update_from_raw_response(dict_src)

    def update_from_raw_response(self, dict_src):
        """
        Standard.

        :param dict_src:
        :return:
        """

        init_options = {
            "TargetGroupArn": lambda x, y: self.init_default_attr(
                x, y, formatted_name="arn"
            ),
            "TargetGroupName": lambda x, y: self.init_default_attr(
                x, y, formatted_name="name"
            ),
            "Protocol": self.init_default_attr,
            "Port": self.init_default_attr,
            "VpcId": self.init_default_attr,
            "HealthCheckProtocol": self.init_default_attr,
            "HealthCheckPort": self.init_default_attr,
            "HealthCheckEnabled": self.init_default_attr,
            "HealthCheckIntervalSeconds": self.init_default_attr,
            "HealthCheckTimeoutSeconds": self.init_default_attr,
            "HealthyThresholdCount": self.init_default_attr,
            "UnhealthyThresholdCount": self.init_default_attr,
            "HealthCheckPath": self.init_default_attr,
            "Matcher": self.init_default_attr,
            "LoadBalancerArns": self.init_default_attr,
            "TargetType": self.init_default_attr,
            "ProtocolVersion": self.init_default_attr,
            "IpAddressType": self.init_default_attr,
        }

        self.init_attrs(dict_src, init_options)

    def _init_object_from_cache(self, dict_src):
        """
        Init the object from saved cache dict
        :param dict_src:
        :return:
        """
        options = {}
        self._init_from_cache(dict_src, options)

    def update_target_health(self, dict_src):
        """
        Update extra information as required
        :param dict_src:
        :return:
        """
        self.target_health = dict_src

    def generate_create_request(self):
        """
        Generate create request dict

        @return:
        """

        request = {
            "Name": self.name,
            "HealthCheckEnabled": self.health_check_enabled,
            "HealthCheckIntervalSeconds": self.health_check_interval_seconds,
            "HealthCheckTimeoutSeconds": self.health_check_timeout_seconds,
            "HealthyThresholdCount": self.healthy_threshold_count,
            "UnhealthyThresholdCount": self.unhealthy_threshold_count,
            "TargetType": self.target_type,
        }

        if self.vpc_id is not None:
            request["VpcId"] = self.vpc_id

        if self.port is not None:
            request["Port"] = self.port

        if self.protocol is not None:
            request["Protocol"] = self.protocol

        if self.health_check_path is not None:
            request["HealthCheckPath"] = self.health_check_path

        if self.health_check_protocol is not None:
            request["HealthCheckProtocol"] = self.health_check_protocol

        if self.health_check_port is not None:
            request["HealthCheckPort"] = self.health_check_port

        request["Tags"] = self.tags

        return request

    def generate_modify_request(self, desired_state):
        """
        Standard.

        :param desired_state:
        :return:
        """

        return self.generate_request_aws_object_modify(desired_state, ["TargetGroupArn"],
                                                       optional=["HealthCheckProtocol",
                                                                 "HealthCheckPort",
                                                                 "HealthCheckPath",
                                                                 "HealthCheckEnabled",
                                                                 "HealthCheckIntervalSeconds",
                                                                 "HealthCheckTimeoutSeconds",
                                                                 "HealthyThresholdCount",
                                                                 "UnhealthyThresholdCount",
                                                                 "Matcher"],
                                                       request_key_to_attribute_mapping=self.request_key_to_attribute_mapping)

    def get_default_attributes(self):
        """
        AWS default values of the target group attributes.
        Some defaults depend on the protocol and the target type.
        https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_TargetGroupAttribute.html

        @return: {attribute key: default value}
        """

        is_udp = self.protocol in ["UDP", "TCP_UDP"]

        if self.protocol in ["HTTP", "HTTPS", None]:
            stickiness_type = "lb_cookie"
        elif self.protocol == "GENEVE":
            stickiness_type = "source_ip_dest_ip"
        else:
            stickiness_type = "source_ip"

        preserve_client_ip = not (self.target_type == "ip" and self.protocol in ["TCP", "TLS"])

        return {
            "deregistration_delay.timeout_seconds": "300",
            "deregistration_delay.connection_termination.enabled": "true" if is_udp else "false",
            "stickiness.enabled": "false",
            "stickiness.type": stickiness_type,
            "stickiness.app_cookie.duration_seconds": "86400",
            "stickiness.lb_cookie.duration_seconds": "86400",
            "load_balancing.cross_zone.enabled": "use_load_balancer_configuration",
            "load_balancing.algorithm.type": "round_robin",
            "load_balancing.algorithm.anomaly_mitigation": "off",
            "slow_start.duration_seconds": "0",
            "target_group_health.dns_failover.minimum_healthy_targets.count": "1",
            "target_group_health.dns_failover.minimum_healthy_targets.percentage": "off",
            "target_group_health.unhealthy_state_routing.minimum_healthy_targets.count": "1",
            "target_group_health.unhealthy_state_routing.minimum_healthy_targets.percentage": "off",
            "lambda.multi_value_headers.enabled": "false",
            "preserve_client_ip.enabled": "true" if preserve_client_ip else "false",
            "proxy_protocol_v2.enabled": "false",
            "target_health_state.unhealthy.connection_termination.enabled": "false" if is_udp else "true",
            "target_health_state.unhealthy.draining_interval_seconds": "0",
            "target_failover.on_deregistration": "no_rebalance",
            "target_failover.on_unhealthy": "no_rebalance",
        }

    def generate_modify_attributes_request(self, desired_state, declarative=True):
        """
        Self is the current state, its attributes must be fetched from AWS.
        Only the attributes with changed values are included in the request.

        :param desired_state: Target group with the desired attributes.
        :param declarative: True - reset the attributes missing in the desired state to AWS defaults.
                            False - ignore the attributes missing in the desired state.
        :return: None if there is nothing to change.
        """

        if desired_state.attributes is None:
            raise ValueError(f"Target group '{desired_state.name}' attributes were not set")

        current = {attribute["Key"]: attribute["Value"] for attribute in self.attributes}
        desired = {attribute["Key"]: attribute["Value"] for attribute in desired_state.attributes}

        if declarative:
            defaults = self.get_default_attributes()
            for key, value in current.items():
                if key in desired:
                    continue
                if key in defaults:
                    desired[key] = defaults[key]
                elif value:
                    logger.warning(f"Target group '{self.name}' attribute '{key}' has no known default, "
                                   f"leaving current value: '{value}'")

        changes = [{"Key": key, "Value": value} for key, value in desired.items() if current.get(key) != value]
        if not changes:
            return None

        return {"TargetGroupArn": self.arn, "Attributes": changes}

    def generate_register_targets_request(self):
        """
        Register defined targets in the target group. Format of the targets:
        Targets=[
        {
            'Id': 'string',
            'Port': 123,
            'AvailabilityZone': 'string'
        },

        @return:
        """

        if self.targets is None:
            return None

        if self.arn is None:
            raise ValueError(f"Target group '{self.name}' arn was not set")

        request = {"TargetGroupArn": self.arn, "Targets": self.targets}

        return request

    def generate_dispose_request(self):
        """
        Trivial

        @return:
        """

        return {"TargetGroupArn": self.arn}
