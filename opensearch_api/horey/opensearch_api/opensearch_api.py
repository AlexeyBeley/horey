"""
Opensearch API
https://opensearch.org/docs/2.12/api-reference/

"""
# pylint: disable= too-many-lines
import copy
import fnmatch
import json
import os
import pathlib
import re
import threading
import time
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

import requests
from horey.h_logger import get_logger
from horey.snapshot_contract.sanitize import sanitize_message
from horey.opensearch_api.opensearch_api_configuration_policy import (
    OpensearchAPIConfigurationPolicy,
)

from horey.opensearch_api.index_pattern import IndexPattern
from horey.opensearch_api.index_management_policy import IndexManagementPolicy
from horey.opensearch_api.monitor import Monitor
from horey.opensearch_api.opensearch_reads import OpensearchReadsMixin
from horey.common_utils.common_utils import CommonUtils

logger = get_logger()

RETRY_STATUS_CODES = (429, 502, 503, 504)
ERROR_EXCERPT_CHARACTERS = 500
# The read-only guard (OpensearchAPI.check_read_only): the paths a read-only client may send, without the query.
READ_ONLY_GET_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"", r"_cluster/(health|settings|stats|pending_tasks|state|allocation/explain)(/.*)?", r"_cat(/[a-z_]+)?(/.*)?", r"_nodes(/[^/]+)*",
    r"_tasks(/[^/]+)?", r"_snapshot(/[^/]+)*", r"_index_template(/[^/]+)?", r"_component_template(/[^/]+)?", r"_template(/[^/]+)?",
    r"_data_stream(/[^/]+)*", r"_alias(/[^/]+)?", r"_aliases", r"_mapping", r"_settings", r"_stats(/[^/]+)?", r"_resolve/index/[^/]+",
    r"_count", r"_search", r"[^_/][^/]*/(_mapping|_settings|_stats|_alias|_aliases|_count|_search)(/[^/]+)*", r"[^_/][^/]*",
    r"_plugins/_ism/(policies(/[^/]+)?|explain(/[^/]+)?)", r"_plugins/_rollup/jobs(/[^/]+)?(/_explain)?", r"_plugins/_transform(/[^/]+)?(/_explain)?",
    r"_plugins/_sm/policies(/[^/]+)?(/_explain)?", r"_plugins/_alerting/(monitors(/[^/]+)?|monitors/alerts|workflows(/[^/]+)?|findings/_search|stats)",
    r"_plugins/_notifications/(configs(/[^/]+)?|features|channels)", r"_plugins/_security/api/(roles|rolesmapping|internalusers|tenants|actiongroups|"
    r"allowlist|account)(/[^/]+)?", r"_plugins/_security/authinfo", r"_dashboards/api/(status|saved_objects/_find)"))
READ_ONLY_POST_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"([^/]+/)?_search", r"_search/scroll", r"([^/]+/)?_count", r"([^/]+/)?_msearch", r"([^/]+/)?_mget", r"_plugins/_alerting/monitors/_search",
    r"_plugins/_alerting/monitors/[^/]+/_execute"))
READ_ONLY_DELETE_PATTERNS = (re.compile(r"_search/scroll"),)


class OpensearchAPIError(RuntimeError):
    """
    An error answer of OpenSearch: status code, method, path and a sanitized excerpt of the body.
    """

    def __init__(self, status_code: int, method: str, request_path: str, body: str):
        self.status_code = status_code
        self.method = method
        self.request_path = request_path
        self.body_excerpt = sanitize_message(str(body or ""))[:ERROR_EXCERPT_CHARACTERS]
        super().__init__(f"Request to opensearch api returned an error {status_code}, the response is:\n{self.body_excerpt}")


class OpensearchReadOnlyError(PermissionError):
    """
    The read-only client refused a request that could change OpenSearch; it was not sent.
    """


class OpensearchDeadlineError(TimeoutError):
    """
    A request (or its retry) would pass the client's deadline; it was not sent.
    """


class OpensearchAPI(OpensearchReadsMixin):  # pylint: disable= too-many-instance-attributes, too-many-public-methods
    """
    API to work with Opensearch 8 API
    """

    def __init__(self, configuration: OpensearchAPIConfigurationPolicy = None, read_only: bool = False, request_timeout: float = 60,
                 retry_attempts: int = 3):
        """
        Init the API client.

        :param configuration: server address and credentials.
        :param read_only: refuse every request that could change OpenSearch (check_read_only), before it is sent
        :param request_timeout: seconds per request
        :param retry_attempts: attempts of a request answered 429, 502, 503 or 504
        """

        self._monitors = None
        self._index_management_policies = None
        self.configuration = configuration
        if self.configuration.server_address.endswith("/"):
            self.configuration.server_address = self.configuration.server_address[:-1]

        self.index_patterns = []
        self.headers = {"Content-Type": "application/json; charset=utf-8"}
        self.read_only = read_only
        self.request_timeout = request_timeout
        self.retry_attempts = retry_attempts
        self.retry_base_seconds = 1.0
        self.retry_max_backoff_seconds = 30.0
        # A monotonic deadline (seconds of clock): no request starts or waits past it (OpensearchDeadlineError).
        self.deadline = None
        self.clock = time.monotonic
        self.sleep = time.sleep
        self.counters_lock = threading.Lock()
        self.requests_total = 0
        self.requests_in_flight = 0
        self.max_in_flight = 0

    @property
    def monitors(self):
        """
        Initialized monitors.

        :return:
        """

        if not self._monitors:
            self.init_monitors()
        return self._monitors

    @property
    def index_management_policies(self):
        """
        Initialized ISM policies.

        :return:
        """

        if not self._index_management_policies:
            self.init_index_management_policies()
        return self._index_management_policies

    def check_read_only(self, method: str, request_path: str) -> None:
        """
        The read-only guard: GET only on the allow-listed read endpoints, POST only to _search, _count, _msearch, _mget
        and a monitor's _execute?dryrun=true, DELETE only to clear a scroll; anything else raises before it is sent.

        :param method:
        :param request_path:
        :return: None, raises OpensearchReadOnlyError
        """

        path, _, query = request_path.lstrip("/").partition("?")
        patterns = {"GET": READ_ONLY_GET_PATTERNS, "POST": READ_ONLY_POST_PATTERNS, "DELETE": READ_ONLY_DELETE_PATTERNS}.get(method.upper(), ())
        allowed = any(pattern.fullmatch(path) for pattern in patterns)
        if allowed and method.upper() == "POST" and path.endswith("/_execute"):
            allowed = "dryrun=true" in query.lower()
        if not allowed:
            raise OpensearchReadOnlyError(f"The read-only OpenSearch client refuses {method.upper()} {path}: only reads are sent")

    def retry_delay(self, response: Any, attempts: int) -> float:
        """
        The wait before the next attempt: Retry-After when OpenSearch sends it, else exponential backoff.

        :param response:
        :param attempts: the attempts made
        :return: seconds
        """

        headers = getattr(response, "headers", None)
        retry_after = headers.get("Retry-After") if isinstance(headers, Mapping) else None
        if isinstance(retry_after, (str, int, float)):
            try:
                return min(max(float(retry_after), 0.0), self.retry_max_backoff_seconds)
            except ValueError:
                pass
        return min(self.retry_base_seconds * 2 ** (attempts - 1), self.retry_max_backoff_seconds)

    def _http(self, method: str, url: str, json_body: Any, data: Any, timeout: float,  # pylint: disable= too-many-arguments, too-many-positional-arguments
              headers: dict[str, str] | None = None) -> Any:
        """
        One HTTP request (the module's requests functions, so tests can patch them).

        :param method:
        :param url:
        :param json_body: GET bodies are sent as json
        :param data: other bodies, already serialized
        :param timeout:
        :param headers: added to the client's headers
        :return: the response
        """

        arguments: dict[str, Any] = {"auth": (self.configuration.user, self.configuration.password), "headers": {**self.headers, **(headers or {})},
                                     "timeout": timeout}
        if method == "GET":
            return requests.get(url, json=json_body, **arguments)
        if data is not None:
            arguments["data"] = data
        return getattr(requests, method.lower())(url, **arguments)

    def send(self, method: str, request_path: str, json_body: Any = None, data: Any = None, accept: tuple[int, ...] = (200, 201),  # pylint: disable= too-many-arguments, too-many-positional-arguments
             headers: dict[str, str] | None = None) -> Any:
        """
        Send a request: the read-only guard, the timeout (never past the deadline), retries with backoff on 429, 502,
        503 and 504 (Retry-After honored), typed errors with a sanitized body excerpt, the request counters.

        :param method: GET, POST, PUT, PATCH, DELETE
        :param request_path: relative to the server address, may hold a query
        :param json_body: a GET body
        :param data: another method's body, serialized
        :param accept: the success status codes
        :param headers: added to the client's headers (e.g. a Dashboards tenant)
        :return: the response
        """

        method = method.upper()
        if self.read_only:
            self.check_read_only(method, request_path)
        url = self.create_request(request_path)
        attempts = 0
        while True:
            attempts += 1
            timeout = self.request_timeout
            if self.deadline is not None:
                remaining = self.deadline - self.clock()
                if remaining <= 0:
                    raise OpensearchDeadlineError(f"{method} {request_path.partition('?')[0]}: the call's deadline is reached")
                timeout = min(timeout, remaining)
            with self.counters_lock:
                self.requests_total += 1
                self.requests_in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.requests_in_flight)
            try:
                response = self._http(method, url, json_body, data, timeout, headers)
            finally:
                with self.counters_lock:
                    self.requests_in_flight -= 1
            if response.status_code in accept:
                return response
            if response.status_code in RETRY_STATUS_CODES and attempts < self.retry_attempts:
                delay = self.retry_delay(response, attempts)
                if self.deadline is not None and self.clock() + delay >= self.deadline:
                    raise OpensearchDeadlineError(f"{method} {request_path.partition('?')[0]}: HTTP {response.status_code}, no time left to retry")
                logger.info(f"OpenSearch answered {response.status_code} to {method} {request_path.partition('?')[0]}, retrying in {delay:.1f} s")
                self.sleep(delay)
                continue
            raise OpensearchAPIError(response.status_code, method, request_path.partition("?")[0], getattr(response, "text", ""))

    def get_json(self, request_path: str, params: dict[str, Any] | None = None, method: str = "GET", body: Any = None,  # pylint: disable= too-many-arguments, too-many-positional-arguments
                 headers: dict[str, str] | None = None) -> Any:
        """
        A JSON answer, typed errors.

        :param request_path:
        :param params: query parameters
        :param method: GET or POST
        :param body: the body (GET: sent as json)
        :param headers: added to the client's headers
        :return: the parsed JSON
        """

        if params:
            request_path = f"{request_path}{'&' if '?' in request_path else '?'}{urlencode(params, doseq=True)}"
        if method.upper() == "GET":
            response = self.send("GET", request_path, json_body=body, headers=headers)
        else:
            response = self.send(method, request_path, data=None if body is None else json.dumps(body), headers=headers)
        try:
            return response.json()
        except ValueError as error_inst:
            raise OpensearchAPIError(response.status_code, method.upper(), request_path.partition("?")[0], "the answer is not JSON") from error_inst

    def get(self, request_path, data=None):
        """
        Execute get call
        @param request_path:
        @param data:
        @return:
        """

        return self.send("GET", request_path, json_body=data).json()

    def post(self, request_path, data):
        """
        Execute post call

        @param data: dict
        @param request_path:
        @return:
        """

        return self.send("POST", request_path, data=json.dumps(data)).json()

    def put(self, request_path, data):
        """
        Execute put call

        @param request_path:
        @return:
        """

        return self.send("PUT", request_path, data=json.dumps(data)).json()

    def patch(self, request_path, data):
        """
        Execute patch call

        @param request_path:
        @param data: list of JSON patch operations
        @return:
        """

        return self.send("PATCH", request_path, data=json.dumps(data)).json()

    def delete(self, request_path):
        """
        Execute delete call
        @param request_path:
        @return:
        """

        return self.send("DELETE", request_path)

    def create_request(self, request: str):
        """
        Create full request based on relative request
        @param request:
        @return:
        """

        if request.startswith("/"):
            request = request[1:]

        return f"{self.configuration.server_address}/{request}"

    def init_monitors(self):
        """
        Init Monitors
        search = {
            "query": {
                "match": {
                    "monitor.name": "*"
                }
            }
        }
        ret = requests.get(f"{self.configuration.server_address}/_plugins/_alerting/monitors/_search", json=search,
                           auth=(self.configuration.user, self.configuration.password), headers=self.headers)

        @return:
        """

        search = {
            "query": {
                "exists": {
                    "field": "monitor"
                }
            },
            "size": 10000
        }

        ret = self.get("_plugins/_alerting/monitors/_search", data=search)
        self._monitors = []
        if len(ret["hits"]["hits"]) < ret["hits"]["total"]["value"]:
            raise NotImplementedError('len(ret["hits"]["hits"]) < ret["hits"]["total"]["value"]:')
        for hit in ret["hits"]["hits"]:
            if list(hit.keys()) != ["_index", "_id", "_version", "_seq_no", "_primary_term", "_score", "_source"]:
                raise NotImplementedError(hit)
            monitor = Monitor(hit["_source"])
            monitor.id = hit["_id"]
            self._monitors.append(monitor)
        return self._monitors

    def init_index_patterns(self):
        """
        Fetch and init.

        :return:
        """

        dict_src = self.get("_index_template")

        self.index_patterns = [IndexPattern(index_template) for index_template in dict_src["index_templates"]]
        return self.index_patterns

    def provision_monitor(self, monitor: Monitor):
        """
        Create or update.

        :return:
        """

        current_monitors = CommonUtils.find_objects_by_values(self.monitors, {"name": monitor.name})
        if len(current_monitors) > 1:
            raise RuntimeError(current_monitors)

        if len(current_monitors) == 1:
            if request := current_monitors[0].generate_update_request(monitor):
                logger.info(f"Updating monitor {current_monitors[0].name}")
                self.put(f"_plugins/_alerting/monitors/{current_monitors[0].id}", request)
                self._monitors = []
            return True

        logger.info(f"Creating monitor {monitor.name}")
        self.post("_plugins/_alerting/monitors", data=monitor.generate_create_request())
        self._monitors = []
        return True

    def dispose_monitor(self, monitor: Monitor):
        """
        Erase monitor.

        :return:
        """

        current_monitors = CommonUtils.find_objects_by_values(self.monitors, {"name": monitor.name})
        if len(current_monitors) > 1:
            raise RuntimeError(current_monitors)

        if len(current_monitors) == 1:
            logger.info(f"Disposing monitor {current_monitors[0].name}")
            self.delete(f"_plugins/_alerting/monitors/{current_monitors[0].id}")

        return True

    def init_index_management_policies(self):
        """
        Init ISM policies.

        @return:
        """

        ret = self.get("_plugins/_ism/policies", data={"size": 10000})
        if len(ret["policies"]) < ret["total_policies"]:
            raise NotImplementedError('len(ret["policies"]) < ret["total_policies"]')

        self._index_management_policies = []
        for hit in ret["policies"]:
            policy = IndexManagementPolicy(hit["policy"])
            policy.id = hit["_id"]
            policy.seq_no = hit["_seq_no"]
            policy.primary_term = hit["_primary_term"]
            self._index_management_policies.append(policy)
        return self._index_management_policies

    def update_index_management_policy_information(self, policy: IndexManagementPolicy) -> bool:
        """
        Update policy attributes from the existing policy with the same policy_id.
        Fetches the current state to get fresh seq_no and primary_term.

        :param policy:
        :return: False if there is no existing policy with this policy_id.
        """

        current_policies = CommonUtils.find_objects_by_values(self.init_index_management_policies(),
                                                              {"policy_id": policy.policy_id})
        if len(current_policies) > 1:
            raise RuntimeError(current_policies)

        if not current_policies:
            return False

        policy.__dict__.update(copy.deepcopy(current_policies[0].__dict__))
        return True

    def provision_index_management_policy(self, policy: IndexManagementPolicy):
        """
        Create or update.

        :return:
        """

        current_policy = IndexManagementPolicy({"policy_id": policy.policy_id})
        if not self.update_index_management_policy_information(current_policy):
            logger.info(f"Creating index management policy {policy.policy_id}")
            self.put(f"_plugins/_ism/policies/{policy.policy_id}", policy.generate_create_request())
            self._index_management_policies = []
        elif request := current_policy.generate_update_request(policy):
            logger.info(f"Updating index management policy {current_policy.policy_id}")
            self.put(f"_plugins/_ism/policies/{current_policy.policy_id}"
                    f"?if_seq_no={current_policy.seq_no}&if_primary_term={current_policy.primary_term}",
                        request)
            self._index_management_policies = []

        self.apply_index_management_policy_to_existing_indices(policy)
        self.validate_index_management_policy_template(policy)
        return True

    @staticmethod
    def _get_ism_template_index_patterns(policy: IndexManagementPolicy):
        """
        Unique index patterns from policy.ism_template.

        :param policy:
        :return:
        """

        ism_templates = policy.ism_template or []
        if isinstance(ism_templates, dict):
            ism_templates = [ism_templates]

        index_patterns = []
        for ism_template in ism_templates:
            for index_pattern in ism_template.get("index_patterns", []):
                if index_pattern not in index_patterns:
                    index_patterns.append(index_pattern)
        return index_patterns

    def validate_index_management_policy_template(self, policy: IndexManagementPolicy, timeout=60, interval=2):
        """
        Create a temporary index matching the policy's ism_template, verify the policy was attached
        to it automatically and delete the index.

        :param policy:
        :param timeout: Seconds to wait for ISM to attach the policy (it is done asynchronously).
        :param interval:
        :return: True. Raises RuntimeError if the policy was not attached.
        """

        index_patterns = [pattern for pattern in self._get_ism_template_index_patterns(policy)
                          if not pattern.startswith("-")]
        if not index_patterns:
            return True

        suffix = f"tmp-ism-validation-{uuid.uuid4().hex[:8]}"
        index_name = index_patterns[0].replace("*", suffix)
        if not fnmatch.fnmatchcase(index_name, index_patterns[0]):
            raise ValueError(f"Can not generate a temporary index name for pattern: {index_patterns[0]}")

        logger.info(f"Validating index management policy {policy.policy_id} with temporary index {index_name}")
        self.put(index_name, {})
        try:
            policy_id_keys = ["index.plugins.index_state_management.policy_id",
                              "index.opendistro.index_state_management.policy_id",
                              "policy_id"]
            deadline = time.monotonic() + timeout
            attached_policy_id = None
            while True:
                explain = self.get(f"_plugins/_ism/explain/{index_name}").get(index_name, {})
                attached_policy_id = next((explain[key] for key in policy_id_keys if explain.get(key)), None)
                if attached_policy_id or time.monotonic() >= deadline:
                    break
                time.sleep(interval)
        finally:
            logger.info(f"Deleting temporary index {index_name}")
            self.delete(index_name)

        if attached_policy_id != policy.policy_id:
            raise RuntimeError(f"New index {index_name} did not get policy {policy.policy_id} from the ism_template, "
                               f"attached policy: {attached_policy_id}")

        return True

    def apply_index_management_policy_to_existing_indices(self, policy: IndexManagementPolicy):
        """
        ISM templates are applied only to newly created indices.
        Attach the policy to the already existing indices matching the policy's ism_template index patterns.
        Indices already managed by a policy are skipped by ISM and are not changed.

        :param policy:
        :return: Number of indices the policy was attached to.
        """

        index_patterns = self._get_ism_template_index_patterns(policy)
        if not index_patterns:
            return 0

        response = self.post(f"_plugins/_ism/add/{','.join(index_patterns)}", {"policy_id": policy.policy_id})
        for failed_index in response.get("failed_indices", []):
            logger.info(f"Policy {policy.policy_id} was not applied to index "
                        f"{failed_index.get('index_name')}: {failed_index.get('reason')}")

        updated_indices = response.get("updated_indices", 0)
        logger.info(f"Applied index management policy {policy.policy_id} to {updated_indices} existing indices")
        return updated_indices

    def dispose_index_management_policy(self, policy: IndexManagementPolicy):
        """
        Erase policy.

        :return:
        """

        current_policies = CommonUtils.find_objects_by_values(self.index_management_policies,
                                                              {"policy_id": policy.policy_id})
        if len(current_policies) > 1:
            raise RuntimeError(current_policies)

        if len(current_policies) == 1:
            logger.info(f"Disposing index management policy {current_policies[0].policy_id}")
            self.delete(f"_plugins/_ism/policies/{current_policies[0].policy_id}")
            self._index_management_policies = []

        return True

    def post_document(self, index_name, data):
        """

        :param index_name:
        :param data:
        :return:
        """

        return self.post(f"{index_name}/_doc", data)

    def put_index_template(self, template_name, index_patterns):
        """

        :param template_name:
        :param index_patterns:
        :return:
        """

        request = {
            "index_patterns": index_patterns,
            "data_stream": {},
            "priority": 100
        }

        return self.put(f"_index_template/{template_name}", request)

    def put_index_pattern(self, pattern_name):
        """

        :param pattern_name:
        :return:
        """

        request = {
            "index_pattern": {
            "title": pattern_name,
            "timeFieldName": "@timestamp"}
        }

        return self.put(f"_index_patterns/{pattern_name}", request)

    def get_all_index_patterns(self):
        """

        :return:
        """

        return self.get("_index_patterns")

    def get_notification_channels_slugs(self):
        """
        Fetch notification channels.
        Note: the response is not returned.

        :return: None
        """

        return self.get("_plugins/_notifications/channels")

    def get_index_templates_raw(self):
        """
        Fetch index templates.
        Note: the response is not returned.

        :return: None
        """

        return self.get("_index_template")

    def get_notification_channels(self):
        """
        Get notification channel configs.

        :return: list of config dicts
        """

        not_configs = self.get("_plugins/_notifications/configs")
        return not_configs["config_list"]

    def provision_notification_channel(self, data):
        """
        Create a notification channel config.

        :param data: notification config request body
        :return: API response
        """

        return self.post("/_plugins/_notifications/configs/", data=data)

    def init_notification_channels(self):
        """
        List channels

        @return:
        """

        ret = self.get("/_plugins/_notifications/channels")

        return ret["channel_list"]

    def init_notification_configs(self):
        """
        Fetch configs

        @return:
        """

        ret = self.get("_plugins/_notifications/configs")
        return ret["config_list"]

    @staticmethod
    def build_query(query=None, time_field="@timestamp", time_from=None, time_to=None):
        """
        Query DSL clause: the query, filtered by the time range.

        :param query: None - match all, str - query_string (Lucene syntax), dict - query DSL clause.
        :param time_field:
        :param time_from: ISO 8601, epoch millis or date math, e.g. "now-1h".
        :param time_to:
        :return:
        """

        if query is None or query == "":
            clause = {"match_all": {}}
        elif isinstance(query, str):
            clause = {"query_string": {"query": query}}
        else:
            clause = query

        if time_from is None and time_to is None:
            return clause

        time_range = {}
        if time_from is not None:
            time_range["gte"] = time_from
        if time_to is not None:
            time_range["lte"] = time_to
        return {"bool": {"must": [clause], "filter": [{"range": {time_field: time_range}}]}}

    def search(self, index, query=None, time_field="@timestamp", time_from=None, time_to=None, size=20,  # pylint: disable= too-many-arguments, too-many-positional-arguments
               sort=None, source_fields=None, aggregations=None, timeout=None, request_cache=None, max_concurrent_shard_requests=None):
        """
        Search documents.

        :param index: index name or pattern, e.g. "logs-horey-*".
        :param query: see build_query.
        :param time_field:
        :param time_from:
        :param time_to:
        :param size: number of hits, 0 - aggregations only.
        :param sort: e.g. [{"@timestamp": "desc"}]. Default: time_field descending.
        :param source_fields: _source fields to return, None - all.
        :param aggregations: aggs DSL.
        :param timeout: the search's own timeout, e.g. "30s": partial results after it (timed_out true).
        :param request_cache: use (True) or skip (False) the shard request cache, None - the index default.
        :param max_concurrent_shard_requests: shard requests per node at once, e.g. 1 to spare a busy cluster.
        :return: raw _search response.
        """

        body = {"query": self.build_query(query, time_field=time_field, time_from=time_from, time_to=time_to),
                "size": size, "track_total_hits": True,
                "sort": sort if sort is not None else [{time_field: {"order": "desc", "unmapped_type": "date"}}]}
        if source_fields:
            body["_source"] = source_fields
        if aggregations:
            body["aggs"] = aggregations
        if timeout:
            body["timeout"] = timeout
        parameters = "ignore_unavailable=true&allow_no_indices=true"
        if request_cache is not None:
            parameters += f"&request_cache={str(bool(request_cache)).lower()}"
        if max_concurrent_shard_requests:
            parameters += f"&max_concurrent_shard_requests={int(max_concurrent_shard_requests)}"
        return self.post(f"{index}/_search?{parameters}", body)

    def count(self, index, query=None, time_field="@timestamp", time_from=None, time_to=None):
        """
        Count the documents matching the query.

        :return: int
        """

        body = {"query": self.build_query(query, time_field=time_field, time_from=time_from, time_to=time_to)}
        return self.post(f"{index}/_count?ignore_unavailable=true&allow_no_indices=true", body)["count"]

    def get_index_mapping_fields(self, index):
        """
        Field names and types, merged over the matching indices.

        :param index: index name or pattern.
        :return: {"field.path": "type" or ["type1", "type2"] when the indices disagree}
        """

        fields = {}

        def walk(properties, prefix):
            for name, definition in (properties or {}).items():
                path = f"{prefix}{name}"
                if "type" in definition:
                    fields.setdefault(path, set()).add(definition["type"])
                for sub_name, sub_definition in (definition.get("fields") or {}).items():
                    fields.setdefault(f"{path}.{sub_name}", set()).add(sub_definition.get("type"))
                walk(definition.get("properties"), f"{path}.")

        for index_mapping in self.get(f"{index}/_mapping").values():
            walk((index_mapping.get("mappings") or {}).get("properties"), "")
        return {path: types.pop() if len(types) == 1 else sorted(types) for path, types in sorted(fields.items())}

    def download_documents(self, file_path, index, query=None, time_field="@timestamp", time_from=None,  # pylint: disable= too-many-arguments, too-many-positional-arguments, too-many-locals
                           time_to=None, source_fields=None, max_documents=100000, batch_size=1000):
        """
        Export the matching documents to a NDJSON file (one _source per line, with _index and _id),
        oldest first, using the scroll API.

        :param file_path:
        :param index:
        :param query: see build_query.
        :param time_field:
        :param time_from:
        :param time_to:
        :param source_fields:
        :param max_documents:
        :param batch_size:
        :return: number of documents written.
        """

        body = {"query": self.build_query(query, time_field=time_field, time_from=time_from, time_to=time_to),
                "size": min(batch_size, max_documents),
                "sort": [{time_field: {"order": "asc", "unmapped_type": "date"}}, "_doc"]}
        if source_fields:
            body["_source"] = source_fields

        written = 0
        response = self.post(f"{index}/_search?scroll=2m&ignore_unavailable=true&allow_no_indices=true", body)
        scroll_ids = set()
        try:
            with open(file_path, "w", encoding="utf-8") as file_handler:
                while True:
                    scroll_ids.add(response.get("_scroll_id"))
                    hits = response["hits"]["hits"]
                    for hit in hits:
                        if written >= max_documents:
                            break
                        document = dict(hit.get("_source") or {})
                        document["_index"] = hit.get("_index")
                        document["_id"] = hit.get("_id")
                        file_handler.write(json.dumps(document) + "\n")
                        written += 1
                    if not hits or written >= max_documents:
                        break
                    response = self.post("_search/scroll", {"scroll": "2m", "scroll_id": response["_scroll_id"]})
        finally:
            scroll_ids.discard(None)
            if scroll_ids:
                try:
                    self.post_raw_delete("_search/scroll", {"scroll_id": list(scroll_ids)})
                except Exception as inst_error:  # pylint: disable= broad-exception-caught
                    logger.warning(f"Failed to clear the scroll context: {inst_error}")
        return written

    def post_raw_delete(self, request_path, data):
        """
        DELETE with a body, e.g. clearing a scroll context.

        :param request_path:
        :param data:
        :return:
        """

        return self.send("DELETE", request_path, data=json.dumps(data), accept=(200, 201, 404))

    def get_monitor(self, monitor_id):
        """
        Alerting monitor definition.

        :param monitor_id:
        :return: monitor dict.
        """

        return self.get(f"_plugins/_alerting/monitors/{monitor_id}").get("monitor") or {}

    def get_alerts(self, alert_state="ALL", monitor_id=None, severity_level="ALL", size=100):
        """
        Alerting plugin alerts, newest first.

        :param alert_state: ALL, ACTIVE, ACKNOWLEDGED, COMPLETED, ERROR, DELETED.
        :param monitor_id:
        :param severity_level: ALL, 1 ... 5.
        :param size:
        :return: alert dicts.
        """

        path = (f"_plugins/_alerting/monitors/alerts?alertState={alert_state}&severityLevel={severity_level}"
                f"&size={size}&sortString=start_time&sortOrder=desc")
        if monitor_id:
            path += f"&monitorId={monitor_id}"
        return self.get(path).get("alerts", [])

    def backup(self, dst_dir: pathlib.Path):
        """
        Backup config.

        :param dst_dir:
        :return:
        """

        os.makedirs(dst_dir, exist_ok=True)

        self.init_monitors()

        monitor_sources = [mon.dict_src for mon in self.monitors]
        with open(dst_dir / "monitors.json", "w", encoding="UTF-8") as fh:
            json.dump(monitor_sources, fh)

        configs = self.init_notification_configs()
        with open(dst_dir / "notification_configs.json", "w", encoding="UTF-8") as fh:
            json.dump(configs, fh)

    def restore(self, dst_dir: pathlib.Path):
        """
        Restore monitors from a backup, pointing them at the only existing notification config.

        :param dst_dir: backup directory created by backup()
        :return:
        """

        configs = self.init_notification_configs()
        if len(configs) != 1:
            raise NotImplementedError("""with open(dst_dir / "notification_configs.json", "w", encoding="UTF-8") as fh: json.dump(configs, fh) """)

        with open(dst_dir / "monitors.json", "r", encoding="UTF-8") as fh:
            lst_src = json.load(fh)
        monitors = [Monitor(dict_src) for dict_src in lst_src]
        for monitor in monitors:
            monitor.triggers[0]["query_level_trigger"]["actions"][0]["destination_id"] = configs[0]["config"]["name"]
            self.provision_monitor(monitor)

    def create_user(self, user_name, password, roles):
        """
        Create user.

        :param user_name:
        :param password:
        :param roles:
        :return:
        """

        if not roles:
            raise ValueError("Create opensearch user roles where not set.")

        if not password:
            raise ValueError("Create opensearch user password was not set.")

        request = {
            "password": password,
            "backend_roles": []
        }
        response = self.put(f"_plugins/_security/api/internalusers/{user_name}", request)
        self.provision_user_roles(user_name, roles)
        return response

    def provision_user_roles(self, user_name, role_names):
        """
        Make the user's roles match the list:
        add the missing roles, then delete the roles that are not in the list.
        Roles granted through wildcard user patterns or backend roles are ignored,
        since they are shared with other users.

        :param user_name: e.g. "user-horey"
        :param role_names: e.g. ["role-horey"]
        :return:
        """

        self.add_user_to_roles(user_name, role_names)

        extra_roles = sorted(self._get_user_explicit_roles(user_name) - set(role_names))
        if extra_roles:
            logger.info(f"Deleting roles {extra_roles} not in the requested list from user '{user_name}'")
            self.delete_user_roles(user_name, extra_roles, raise_if_still_granted=False)

    def _get_user_explicit_roles(self, user_name):
        """
        Roles assigned directly on the user or through role mappings listing the user's exact name.
        Wildcard user patterns and backend roles are not included.

        :param user_name: e.g. "user-horey"
        :return: set of role names
        """

        user = self.get(f"_plugins/_security/api/internalusers/{user_name}")[user_name]
        roles = set(user.get("opendistro_security_roles") or [])

        mappings = self.get("_plugins/_security/api/rolesmapping")
        for role_name, mapping in mappings.items():
            if isinstance(mapping, dict) and user_name in (mapping.get("users") or []):
                roles.add(role_name)

        return roles

    def add_user_to_roles(self, user_name, role_names):
        """
        Add the user to each role's mapping, preserving the mapping's existing users.
        PUT replaces the whole mapping, so all current fields are sent back
        with the new user appended.

        :param user_name: e.g. "user-horey"
        :param role_names: e.g. ["role-horey"]
        :return:
        """

        mappings = self.get("_plugins/_security/api/rolesmapping")

        for role_name in role_names:
            mapping = mappings.get(role_name) or {}
            users = mapping.get("users") or []
            if user_name in users:
                logger.info(f"User '{user_name}' is already mapped to role '{role_name}'")
                continue

            logger.info(f"Adding user '{user_name}' to role mapping '{role_name}'")
            self._put_role_mapping_users(role_name, mapping, users + [user_name])

    def _put_role_mapping_users(self, role_name, mapping, users):
        """
        Replace the users of a role mapping, preserving all its other fields.
        PUT replaces the whole mapping, so every current field must be sent back.

        :param role_name: e.g. "role-horey"
        :param mapping: current mapping dict, empty if the mapping does not exist
        :param users: full new users list
        :return:
        """

        request = {
            "users": users,
            "backend_roles": mapping.get("backend_roles") or [],
            "hosts": mapping.get("hosts") or [],
        }
        if mapping.get("and_backend_roles"):
            request["and_backend_roles"] = mapping["and_backend_roles"]
        if mapping.get("description"):
            request["description"] = mapping["description"]

        return self.put(f"_plugins/_security/api/rolesmapping/{role_name}", request)

    def delete_user_roles(self, user_name, role_names, raise_if_still_granted=True):
        """
        Remove roles from the user:
        1. Roles assigned directly on the internal user.
        2. Role mappings listing the user's exact name under "users".
        3. Wildcard user patterns and backend role matches are shared with other users,
           so they are not changed. If a role is still granted that way, an error is raised
           unless raise_if_still_granted is False.

        :param user_name: e.g. "user-horey"
        :param role_names: e.g. ["role-horey"]
        :param raise_if_still_granted: raise if a role is still granted through wildcards or backend roles
        :return:
        """

        role_names = set(role_names)

        user = self.get(f"_plugins/_security/api/internalusers/{user_name}")[user_name]
        direct_roles = user.get("opendistro_security_roles") or []
        remaining_direct_roles = [role for role in direct_roles if role not in role_names]
        if remaining_direct_roles != direct_roles:
            logger.info(f"Removing direct roles {sorted(set(direct_roles) - set(remaining_direct_roles))} "
                        f"from user '{user_name}'")
            self.patch(f"_plugins/_security/api/internalusers/{user_name}",
                       [{"op": "replace", "path": "/opendistro_security_roles", "value": remaining_direct_roles}])

        mappings = self.get("_plugins/_security/api/rolesmapping")
        for role_name in sorted(role_names):
            mapping = mappings.get(role_name)
            if not isinstance(mapping, dict):
                continue

            users = mapping.get("users") or []
            if user_name not in users:
                continue

            logger.info(f"Removing user '{user_name}' from role mapping '{role_name}'")
            self._put_role_mapping_users(role_name, mapping, [user for user in users if user != user_name])

        if not raise_if_still_granted:
            return

        still_granted = sorted(role_names.intersection(self.get_user_roles(user_name)))
        if still_granted:
            raise RuntimeError(f"User '{user_name}' still has roles {still_granted} through wildcard user "
                               "patterns or backend roles in role mappings. These are shared with other "
                               "users and must be changed manually.")

    def get_user_roles(self, user_name):
        """
        Get all security roles the user gets, sorted by name.

        Checks:
        1. Roles assigned directly on the internal user.
        2. Role mappings listing the user under "users" (wildcards supported).
        3. Role mappings matching the user's backend roles (wildcards supported).

        :param user_name: e.g. "user-horey"
        :return: sorted list of role names
        """

        user = self.get(f"_plugins/_security/api/internalusers/{user_name}")[user_name]
        roles = set(user.get("opendistro_security_roles") or [])
        user_backend_roles = user.get("backend_roles") or []

        def backend_role_matches(pattern):
            """
            Check whether any of the user's backend roles matches the pattern.

            :param pattern: backend role name or wildcard, e.g. "team-horey-*"
            :return: bool
            """

            return any(fnmatch.fnmatchcase(backend_role, pattern) for backend_role in user_backend_roles)

        mappings = self.get("_plugins/_security/api/rolesmapping")
        for role_name, mapping in mappings.items():
            if not isinstance(mapping, dict):
                continue

            if any(fnmatch.fnmatchcase(user_name, pattern) for pattern in mapping.get("users") or []):
                roles.add(role_name)
                continue

            if any(backend_role_matches(pattern) for pattern in mapping.get("backend_roles") or []):
                roles.add(role_name)
                continue

            and_backend_roles = mapping.get("and_backend_roles") or []
            if and_backend_roles and all(backend_role_matches(pattern) for pattern in and_backend_roles):
                roles.add(role_name)

        return sorted(roles)
