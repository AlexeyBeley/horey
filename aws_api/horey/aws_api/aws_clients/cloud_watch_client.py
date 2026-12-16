"""
AWS client to handle cloud watch entities
"""

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.aws_services_entities.cloud_watch_alarm import CloudWatchAlarm
from horey.aws_api.aws_services_entities.cloud_watch_metric import CloudWatchMetric
from horey.aws_api.base_entities.aws_account import AWSAccount
from horey.aws_api.base_entities.region import Region
from horey.h_logger import get_logger

logger = get_logger()


class CloudWatchClient(Boto3Client):
    """
    Client to work with cloud watch entities API
    """

    def __init__(self, aws_account=None):
        client_name = "cloudwatch"
        super().__init__(client_name, aws_account=aws_account)

    def yield_cloud_watch_metrics(self):
        """
        Yields metrics - made to handle large amounts of data, in order to prevent the OOM collapse.
        :return:
        """
        for region in AWSAccount.get_aws_account().regions.values():
            yield from self.execute(self.get_session_client(region=region).list_metrics, "Metrics")

    def yield_metrics_raw(self, region, filters_req=None):
        """
        Generator for standard region fetcher

        :param region:
        :param filters_req:
        :return:
        """

        yield from self.execute(self.get_session_client(region=region).list_metrics, "Metrics",
                                     filters_req=filters_req)

    def yield_metrics(self, region, filters_req=None):
        """
        Yield metric objects

        :param region:
        :param filters_req:
        :return:
        """

        for metric_raw in self.yield_metrics_raw(region, filters_req=filters_req):
            yield CloudWatchMetric(metric_raw)

    def get_all_metrics(self, update_info=False):
        """
        Get all metrics

        :return:
        """

        regional_fetcher_generator = self.yield_metrics_raw
        return list(self.regional_service_entities_generator(regional_fetcher_generator, CloudWatchMetric,
                                                             update_info=update_info))

    def get_all_alarms(self, update_info=False, region=None):
        """
        Get all alarms in all regions.

        :return:
        """

        regional_fetcher_generator = self.regional_fetcher_generator_alarms
        regions = [region] if region else None
        return list(self.regional_service_entities_generator(regional_fetcher_generator, CloudWatchAlarm,
                                                             update_info=update_info,
                                                             regions=regions))

    def yield_alarms(self, region: Region):
        """
        Yield alarms
        """

        yield from self.regional_service_entities_generator(self.regional_fetcher_generator_alarms,
                                                             CloudWatchAlarm,
                                                             update_info=True,
                                                             regions=[region])

    def regional_fetcher_generator_alarms(self, region, filters_req=None):
        """
        Generator. Yield over the fetched alarms.

        :return:
        """

        logger.info(f"Executing describe_alarms with {filters_req}")
        for dict_src in self.execute(self.get_session_client(region=region).describe_alarms, None, raw_data=True,
                                     filters_req=filters_req):
            if len(dict_src["CompositeAlarms"]) != 0:
                raise NotImplementedError("CompositeAlarms")
            yield from dict_src["MetricAlarms"]

    def update_alarm_information(self, alarm:CloudWatchAlarm):
        """
        Standard.

        :param alarm:
        :return:
        """

        responses = list(self.regional_fetcher_generator_alarms(alarm.region, filters_req={"AlarmNames": [alarm.name]}))
        if len(responses) > 1:
            raise RuntimeError(f"Found more then 1 alarm with name '{alarm.name}' in region: {alarm.region.region_mark}")
        if not responses:
            return False
        alarm.update_from_raw_response(responses[0])
        return True

    def set_cloudwatch_alarm(self, alarm: CloudWatchAlarm):
        """
        Provision alarm.

        :param alarm:
        :return:
        """

        request_dict = alarm.generate_create_request()
        logger.info(
            f"Creating cloudwatch alarm '{alarm.name}' in region '{alarm.region}: {request_dict}'"
        )
        for response in self.execute(
                self.get_session_client(region=alarm.region).put_metric_alarm, "ResponseMetadata",
                filters_req=request_dict
        ):
            if response["HTTPStatusCode"] != 200:
                raise RuntimeError(f"{response}")
            self.clear_cache(CloudWatchAlarm)

        alarms_by_name = list(self.regional_fetcher_generator_alarms(alarm.region, filters_req={"AlarmNames": [alarm.name]}))
        if len(alarms_by_name) != 1:
            raise RuntimeError(f"Was not able to find single alarm by name '{alarm.name}' in region '{alarm.region.region_mark}'")

        alarm.update_from_raw_response(alarms_by_name[0])

    def put_metric_data_raw(self, region, request_dict):
        """
        {Namespace:'string',
            MetricData:[]
        }

        :param request_dict:
        :return:
        """

        logger.info(f"Putting metric data: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).put_metric_data,
                None,
                raw_data=True,
                filters_req=request_dict,
        ):
            del response["ResponseMetadata"]
            return response

    def get_metric_data_raw(self, region, request_dict):
        """
        Fetch metric data.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Getting metric data: {request_dict}")

        return list(self.execute(
            self.get_session_client(region=region).get_metric_data,
            "MetricDataResults",
            raw_data=True,
            filters_req=request_dict,
        ))

    def get_metric_statistics_raw(self, region, request_dict):
        """
        Fetch metric data.

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Getting metric statistics: {request_dict}")

        return list(self.execute(
            self.get_session_client(region=region).get_metric_statistics,
            None,
            raw_data=True,
            filters_req=request_dict,
        ))

    def set_alarm_state_raw(self, region, request_dict):
        """
          AlarmName='string',
          StateValue='OK'|'ALARM'|'INSUFFICIENT_DATA',
          StateReason='string',

        :param region:
        :param request_dict:
        :return:
        """

        logger.info(f"Setting alarm state: {request_dict}")

        for response in self.execute(
                self.get_session_client(region=region).set_alarm_state,
                None,
                raw_data=True,
                filters_req=request_dict,
                instant_raise=True
        ):
            self.clear_cache(CloudWatchAlarm)
            return response

    def set_alarm_ok(self, alarm):
        """
        Change the alarm state to OK

        :param alarm:
        :return:
        """

        dict_request = {"AlarmName": alarm.name,
                        "StateValue": "OK",
                        "StateReason": "Explicitly changed state to OK"}

        return self.set_alarm_state_raw(alarm.region, dict_request)

    def set_alarm_state(self, alarm, state):
        """
        Change the alarm state

        :param state:
        :param alarm:
        :return:
        """

        if state not in ["OK", "ALARM"]:
            raise ValueError(state)

        dict_request = {"AlarmName": alarm.name,
                        "StateValue": state,
                        "StateReason": f"Explicitly changed state to {state}"}

        return self.set_alarm_state_raw(alarm.region, dict_request)

    def dispose_alarms(self, alarms):
        """
        Dispose alarms.
        Request size 109447 exceeded 40960 bytes
        :param alarms:
        :return:
        """

        if not alarms:
            return True

        alarms_offset = 0

        while alarms_offset < len(alarms):
            alarms_to_del = alarms[alarms_offset: alarms_offset + 100]
            dict_request = {"AlarmNames": [alarm.name for alarm in alarms_to_del]}
            logger.info(
                f"Disposing cloudwatch alarms in region '{alarms_to_del[0].region}': {dict_request}"
            )

            for _ in self.execute(
                self.get_session_client(region=alarms[0].region).delete_alarms,
                None,
                raw_data=True,
                filters_req=dict_request,
            ):
                pass
            alarms_offset += 100
        self.clear_cache(CloudWatchAlarm)
        return True

    def yield_list_metrics_raw(self, region, filters_req=None):
        """
        ListMetrics "Metrics" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListMetrics request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_metrics, "Metrics",
                                        filters_req=filters_req)

    def get_metric_data_page_raw(self, region, filters_req=None):
        """
        GetMetricData response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetMetricData request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_metric_data, filters_req=filters_req)
