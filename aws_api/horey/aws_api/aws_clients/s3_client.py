"""
AWS s3 client to handle s3 service API requests.
"""
# pylint: disable= too-many-lines
import copy
import datetime
import os
import base64
import hashlib
import threading
import time
from enum import Enum
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from horey.aws_api.aws_clients.boto3_client import Boto3Client
from horey.aws_api.aws_services_entities.s3_bucket import S3Bucket
from horey.h_logger import get_logger
from horey.aws_api.base_entities.region import Region

logger = get_logger()


# pylint: disable= too-many-instance-attributes
class UploadTask:
    """
    File part or single file uploading task.
    Characters that might require special handling
    The following characters in a key name might require additional code handling
    and likely need to be URL encoded or referenced as HEX. Some of these are non-printable
    characters that your browser might not handle, which also requires special handling:
    Ampersand ("&")
    Dollar ("$")
    ASCII character ranges 00–1F hex (0–31 decimal) and 7F (127 decimal)
    'At' symbol ("@")
    Equals ("=")
    Semicolon (";")
    Colon (":")
    Plus ("+")
    Space – Significant sequences of spaces might be lost in some uses (especially multiple spaces)
    Comma (",")
    Question mark ("?")
    Characters to avoid
    Avoid the following characters in a key name because of significant special handling for consistency across all applications.
    Backslash ("\")
    Left curly brace ("{")
    Non-printable ASCII characters (128–255 decimal characters)
    Caret ("^")
    Right curly brace ("}")
    Percent character ("%")
    Grave accent / back tick ("`")
    Right square bracket ("]")
    Quotation marks
    'Greater Than' symbol (">")
    Left square bracket ("[")
    Tilde ("~")
    'Less Than' symbol ("<")
    'Pound' character ("#")
    Vertical bar / pipe ("|")
    """

    # pylint: disable= too-many-arguments
    # pylint: disable= too-many-positional-arguments
    def __init__(
            self, task_id, task_type, file_path, bucket_name, key_name, extra_args=None
    ):
        self.id = task_id
        self.task_type = task_type
        self.file_path = file_path
        self.offset_index = None
        self.offset_length = None
        self.key_name = key_name
        self.bucket_name = bucket_name
        self.start_time = None
        self.started = False
        self.finished = False
        self.upload_id = None
        self.extra_args = extra_args
        self.attempts = []
        self.error = None
        self.part_number = None

    class Type(Enum):
        """
        Task's types.
        """

        FILE = 0
        PART = 1


class TasksQueue:
    """
    Tasks waiting to be uploaded. Tasks can be in an uploading state, waiting for upload beginning,
    upload failed or upload finished states.
    """

    TASKS_DICT = {}

    def __init__(self, max_queue_size):
        self._max_queue_size = max_queue_size

    @property
    def max_queue_size(self):
        """
        Max items.
        :return:
        """
        return self._max_queue_size

    @max_queue_size.setter
    def max_queue_size(self, value):
        """
        Max items.
        :param value:
        :return:
        """
        self._max_queue_size = value

    def put(self, task):
        """
        Insert the task into the queue.

        @param task:
        @return:
        """
        if len(TasksQueue.TASKS_DICT) >= self.max_queue_size:
            raise self.FullQueueError()
        TasksQueue.TASKS_DICT[task.id] = task

    @staticmethod
    def empty():
        """
        Check if the queue is empty.

        @return:
        """
        return len(TasksQueue.TASKS_DICT) == 0

    @staticmethod
    def remove(task):
        """
        Remove the task from the queue.

        @param task:
        @return:
        """
        del TasksQueue.TASKS_DICT[task.id]

    def prune_finished(self):
        """
        Remove successfully finished tasks.
        If the task failed to upload:
        1) If the thread was complete - mark the task as not running for rerun.
        2) If the thread was unexpectedly killed raises TaskThreadError.
        @return:
        """
        finished_tasks = []
        keys = list(self.TASKS_DICT)[:]
        for key in keys:
            task = self.TASKS_DICT.get(key)
            if task is None:
                continue

            if task.finished:
                if task.succeed:
                    finished_tasks.append(task)
                    continue

                task.finished = False
                task.started = False
            elif task.error is not None:
                raise self.TaskThreadError(
                    f"Thread failed with error: {repr(task.error)}"
                ).with_traceback(task.error.__traceback__)

        for task in finished_tasks:
            self.remove(task)

        return finished_tasks

    def get_next_ready(self):
        """
        Returns the first not started task in the queue.

        @return:
        """
        keys = list(self.TASKS_DICT)[:]
        for key in keys:
            task = self.TASKS_DICT.get(key)
            if task is None:
                continue
            if not task.started:
                return task

        return None

    class FullQueueError(RuntimeError):
        """
        The queue is full exception.
        """

    class TaskThreadError(RuntimeError):
        """
        A thread handling the task threw exception.
        """


class S3Client(Boto3Client):
    """
    Client to handle specific aws service API calls.
    """

    TASKS_QUEUE = None
    THREAD_POOL_EXECUTOR = None

    def __init__(self, aws_account=None):
        client_name = "s3"
        super().__init__(client_name, aws_account=aws_account)
        self._multipart_chunk_size = 8 * 1024 * 1024
        self._max_queue_size = 1000
        self._multipart_threshold = 10 * 1024 * 1024
        self._max_concurrent_requests = 70
        self.finished_uploading_flow = False
        self.multipart_uploads = {}
        self._tasks_manager_thread_keepalive = None
        self._tasks_manager_thread_progress_time_limit = datetime.timedelta(minutes=20)
        self._md5_validate = False

    @property
    def md5_validate(self):
        """
        Validate or not the files

        :return:
        """
        return self._md5_validate

    @md5_validate.setter
    def md5_validate(self, value):
        """
        Validate or not the files

        :param value:
        :return:
        """
        self._md5_validate = value

    @property
    def multipart_chunk_size(self):
        """
        Break multipart up to this size

        :return:
        """
        return self._multipart_chunk_size

    @multipart_chunk_size.setter
    def multipart_chunk_size(self, value):
        """
        Break multipart up to this size

        :param value:
        :return:
        """
        self.validate_int(value, min_value=5 * 1024 * 1024)
        self._multipart_chunk_size = value

    @property
    def max_queue_size(self):
        """
        How many items can be in queue

        :return:
        """
        return self._max_queue_size

    @max_queue_size.setter
    def max_queue_size(self, value):
        """
        How many items can be in queue

        :param value:
        :return:
        """
        self.validate_int(value)
        self._max_queue_size = value

        if S3Client.TASKS_QUEUE.max_queue_size == value:
            return

        S3Client.TASKS_QUEUE.max_queue_size = value

    @property
    def tasks_queue(self):
        """
        Single tasks' queue
        :return:
        """
        if S3Client.TASKS_QUEUE is None:
            S3Client.TASKS_QUEUE = TasksQueue(self.max_queue_size)

        return S3Client.TASKS_QUEUE

    @property
    def thread_pool_executor(self):
        """
        Must be single executor.

        :return:
        """
        if S3Client.THREAD_POOL_EXECUTOR is None:
            S3Client.THREAD_POOL_EXECUTOR = ThreadPoolExecutor(
                max_workers=self.max_concurrent_requests
            )
        return S3Client.THREAD_POOL_EXECUTOR

    @property
    def multipart_threshold(self):
        """
        Break the file larger than this threshold.

        :return:
        """
        return self._multipart_threshold

    @multipart_threshold.setter
    def multipart_threshold(self, value):
        """
        Break the file larger than this threshold.

        :return:
        """
        self.validate_int(value)
        self._multipart_threshold = value

    @property
    def max_concurrent_requests(self):
        """
        Number of threads.

        :return:
        """
        return self._max_concurrent_requests

    @max_concurrent_requests.setter
    def max_concurrent_requests(self, value):
        """
        Number of threads.

        :param value:
        :return:
        """
        self.validate_int(value)
        self._max_concurrent_requests = value

        if S3Client.THREAD_POOL_EXECUTOR is not None:
            raise RuntimeError(
                "Can not change max_concurrent_requests for running executor"
            )

    @staticmethod
    def validate_int(value, min_value=1, max_value=None):
        """
        Check the value is valid int.

        :param value:
        :param min_value:
        :param max_value:
        :return:
        """
        if not isinstance(value, int):
            raise ValueError(f"{value} is not int")

        if value < min_value:
            raise ValueError(f"{value} < {min_value}")

        if max_value is not None:
            if value > max_value:
                raise ValueError(f"{value} > {max_value}")

    def yield_bucket_objects(self, bucket, custom_filters=None, bucket_name=None, get_tags=False):
        """
        Yield over specific bucket keys in order to handle OOM issue.

        :param get_tags:
        :param custom_filters:
        :param bucket_name:
        :param bucket:
        :return:
        """

        bucket_name = bucket_name if bucket_name is not None else bucket.name
        max_keys = 1000
        try:
            start_after = ""
            while start_after is not None:
                counter = 0
                filters_req = {
                    "Bucket": bucket_name,
                    "StartAfter": start_after,
                    "MaxKeys": max_keys,
                }
                if custom_filters is not None:
                    filters_req.update(custom_filters)

                for response in self.execute(
                        self.get_session_client().list_objects_v2, None, raw_data=True,
                        filters_req=filters_req
                ):
                    if response.get("KeyCount") == 0:
                        start_after = None
                        break
                    counter += response.get("KeyCount")
                    bucket_object = None
                    for object_info in response["Contents"]:
                        bucket_object = S3Bucket.BucketObject(object_info)
                        if get_tags:
                            bucket_object.tags = self.get_object_tagging_raw(bucket.region, {"Bucket": bucket.name, "Key": bucket_object.key})
                        yield bucket_object
                    start_after = bucket_object.key if counter == max_keys else None

        except Exception as inst:
            if "AccessDenied" in repr(inst):
                print(
                    f"yield_bucket_objects failed {bucket.name}: {repr(inst)}"
                )
            else:
                raise

    def get_bucket_object(self, bucket: S3Bucket, bucket_object: S3Bucket.BucketObject):
        """
        Download bucket key data.

        @param bucket:
        @param bucket_object:
        @return:
        """

        for response in self.execute(
                self.get_session_client().get_object,
                None,
                raw_data=True,
                filters_req={"Bucket": bucket.name, "Key": bucket_object.key},
        ):
            return response["Body"].read()

        raise ValueError(f"Object '{bucket_object.key}' does not exist in bucket '{bucket.name}'")

    def get_bucket_object_file(self, bucket: S3Bucket, bucket_object: S3Bucket.BucketObject, file_path: Path):
        """
        Download bucket key data and write to file.

        @param bucket:
        @param bucket_object:
        @param file_path:
        @return:
        """

        data = self.get_bucket_object(bucket, bucket_object)
        with open(file_path, "wb") as file_handler:
            file_handler.write(data)
        return True

    def update_bucket_information(self, bucket: S3Bucket):
        """
        Update bucket full information.

        @param bucket:
        @return:
        """

        current_bucket_information = list(
            self.execute(
                self.get_session_client().head_bucket,
                None,
                raw_data=True,
                filters_req={"Bucket": bucket.name},
                exception_ignore_callback=lambda x: ": Not Found" in repr(x)
            )
        )
        if not current_bucket_information:
            return False
        if len(current_bucket_information) > 1:
            raise RuntimeError(f"Was not able to find single bucket: {bucket.name}")
        current_bucket_information = current_bucket_information[0]
        bucket.update_from_raw_response(current_bucket_information)

        try:
            update_info = list(
                self.execute(
                    self.get_session_client().get_bucket_acl,
                    "Grants",
                    filters_req={"Bucket": bucket.name},
                    instant_raise=True
                )
            )
            bucket.update_acl(update_info)

            location_info = list(
                self.execute(
                    self.get_session_client().get_bucket_location,
                    "LocationConstraint",
                    filters_req={"Bucket": bucket.name},
                )
            )
            bucket.update_location(location_info)
        except Exception as inst:
            repr_inst = repr(inst)
            if "NoSuchBucket" in repr_inst:
                return False
            if "AccessDenied" in repr_inst:
                logger.error(
                    f"Init bucket full information failed {bucket.name}: {repr_inst}"
                )
            elif "IllegalLocationConstraintException" in repr_inst:
                logger.error(
                    f"Init bucket full information failed {bucket.name}: {repr_inst}"
                )
            else:
                raise

        dict_src_tmp = self.get_bucket_website_raw({"Bucket": bucket.name})
        if dict_src_tmp is not None:
            bucket.update_website(dict_src_tmp)

        for update_info in self.execute(
                self.get_session_client().get_bucket_policy,
                "Policy",
                filters_req={"Bucket": bucket.name},
                exception_ignore_callback=lambda error_inst: "NoSuchBucketPolicy" in repr(error_inst) or
                                                             "AccessDenied" in repr(error_inst)):
            bucket.update_policy(update_info)
        return True

    def get_bucket_website_raw(self, filters_req):
        """
        Get website information

        :param filters_req:
        :return:
        """
        for response in self.execute(
                self.get_session_client().get_bucket_website,
                None,
                filters_req=filters_req,
                raw_data=True,
                exception_ignore_callback=lambda error_inst: "NoSuchWebsiteConfiguration" in repr(error_inst)
        ):
            del response["ResponseMetadata"]
            return response

    def get_all_buckets(self, full_information=True):
        """
        Get all S3 buckets - if full_information set fetches all bucket keys' information.

        :param full_information: Extended bucket information
        :return:
        """
        final_result = []
        all_buckets = list(self.execute(self.get_session_client().list_buckets, "Buckets"))
        len_all_buckets = len(all_buckets)

        for i in range(len_all_buckets):
            response = all_buckets[i]
            obj = S3Bucket(response)

            print(f"Init bucket {obj.name}:  {i}/{len_all_buckets}")

            final_result.append(obj)

            if full_information:
                self.update_bucket_information(obj)

        return final_result

    # pylint: disable= too-many-arguments
    # pylint: disable= too-many-positional-arguments
    def upload(
            self,
            bucket_name,
            src_object_path,
            dst_root_key,
            keep_src_object_name=True,
            extra_args=None,
            metadata_callback=None,
    ):
        """
        Upload file or directory tree to s3 bucket.
        extra_args values
        https://boto3.amazonaws.com/v1/documentation/api/latest/guide/s3-uploading-files.html#the-extraargs-parameter
        https://boto3.amazonaws.com/v1/documentation/api/1.9.42/guide/s3.html
        ALLOWED_UPLOAD_ARGS = ['ACL', 'CacheControl', 'ContentDisposition', 'ContentEncoding', 'ContentLanguage',
         'ContentType', 'Expires', 'GrantFullControl', 'GrantRead', 'GrantReadACP', 'GrantWriteACP', 'Metadata',
          'RequestPayer', 'ServerSideEncryption', 'StorageClass', 'SSECustomerAlgorithm', 'SSECustomerKey',
           'SSECustomerKeyMD5', 'SSEKMSKeyId', 'WebsiteRedirectLocation']

        @param bucket_name: S3 bucket name.
        @param src_object_path: File or directory path
        @param dst_root_key: Bucket key name - root of the copied tree.
        @param keep_src_object_name: If True: src_object base name preserved.
        @return: None
        """

        dst_root_key = dst_root_key.lstrip("/").rstrip("/")
        start_time = datetime.datetime.now()

        self.finished_uploading_flow = False
        self._tasks_manager_thread_keepalive = datetime.datetime.now()

        thread = threading.Thread(target=self.start_tasks_manager_thread)
        thread.start()

        self.start_uploading_object(
            bucket_name,
            src_object_path,
            dst_root_key,
            keep_src_object_name=keep_src_object_name,
            extra_args=extra_args,
            metadata_callback=metadata_callback,
        )
        self.finished_uploading_flow = True

        sleep_time = 0.5

        while not self.tasks_queue.empty():
            if self._tasks_manager_thread_keepalive is None:
                raise RuntimeError("Tasks manager thread is dead")

            if (
                    self._tasks_manager_thread_keepalive
                    + self._tasks_manager_thread_progress_time_limit
                    < datetime.datetime.now()
            ):
                raise TimeoutError(
                    f"Tasks manager thread was not updated for {self._tasks_manager_thread_progress_time_limit}"
                )

            logger.info(
                f"Main thread waiting for all tasks to finish. Going to sleep for {sleep_time}"
            )
            time.sleep(sleep_time)

        end_time = datetime.datetime.now()
        logger.info(
            f"Upload with args {bucket_name, src_object_path, dst_root_key, keep_src_object_name} "
            f"finished in {end_time - start_time}"
        )

    # pylint: disable= too-many-arguments
    # pylint: disable= too-many-positional-arguments
    def start_uploading_object(
            self,
            bucket_name,
            src_object_path,
            dst_root_key,
            keep_src_object_name=True,
            extra_args=None,
            metadata_callback=None,
    ):
        """
        Start the flow of uploading local object - file or folder.

        @param bucket_name: S3 dst bucket name
        @param src_object_path: Local object path
        @param dst_root_key: Root of the s3 keys tree.
        @param keep_src_object_name: Keep the object name /overwrite with the dst_root_key
        @return:
        """
        logger.info(f"Uploading '{src_object_path}' to S3 bucket '{bucket_name}'")

        key_name = (
            dst_root_key
            if not keep_src_object_name
            else f"{dst_root_key}/{os.path.basename(src_object_path)}"
        )
        key_name = key_name.strip("/")
        if os.path.isdir(src_object_path):
            return self.upload_directory(
                bucket_name,
                src_object_path,
                key_name,
                extra_args=extra_args,
                metadata_callback=metadata_callback,
            )

        if not os.path.exists(src_object_path):
            raise ValueError(f"Local object does not exist {src_object_path}")

        if key_name == "":
            raise ValueError(
                "key_name is not set while keep_src_object_name is set to False"
            )

        return self.start_uploading_file_task(
            bucket_name,
            src_object_path,
            key_name,
            extra_args=extra_args,
            metadata_callback=metadata_callback,
        )

    def start_tasks_manager_thread(self):
        """
        Start the thread manages tasks:
        * Runs new tasks
        * Reruns failed tasks
        * Removes successful tasks

        @return:
        """
        progress_time_limit = (
                datetime.datetime.now() + self._tasks_manager_thread_progress_time_limit
        )

        for _ in range(60):
            if not self.tasks_queue.empty():
                break
            logger.info(
                "Tasks manager thread waiting for first tasks in tasks queue to start running"
            )
            time.sleep(0.5)
        else:
            raise TimeoutError()

        while not self.tasks_queue.empty() or not self.finished_uploading_flow:
            self._tasks_manager_thread_keepalive = datetime.datetime.now()

            try:
                finished_tasks = self.tasks_queue.prune_finished()
            except self.tasks_queue.TaskThreadError:
                self._tasks_manager_thread_keepalive = None
                self.finished_uploading_flow = True
                raise

            logger.info(f"Finished {len(finished_tasks)} tasks")
            self.finish_multipart_uploads(finished_tasks)

            task = self.tasks_queue.get_next_ready()

            if task is None:
                if datetime.datetime.now() > progress_time_limit:
                    self._tasks_manager_thread_keepalive = None
                    raise TimeoutError(
                        "tasks_manager_thread can not fetch ready task for"
                        f" {self._tasks_manager_thread_progress_time_limit}"
                    )
                logger.info("Tasks manager thread waiting for tasks in tasks queue")
                time.sleep(0.5)
                continue

            progress_time_limit = (
                    datetime.datetime.now() + self._tasks_manager_thread_progress_time_limit
            )

            if task.attempts and "Access Denied" in task.attempts[-1]:
                self._tasks_manager_thread_keepalive = None
                raise RuntimeError(
                    f"Uploading file {task.file_path} failed with {task.attempts[-1]}"
                )

            self.execute_s3_upload_task(task)

    def finish_multipart_uploads(self, finished_tasks):
        """
        Goes over finished tasks- if there are finished multipart tasks sends complete request to AWS.

        @param finished_tasks: List of successfully completed tasks.
        @return:
        """
        finished_parts = []
        for task in finished_tasks:
            if task.task_type != task.Type.PART:
                continue
            if task.upload_id in finished_parts:
                continue

            finished_parts.append(task.upload_id)
            for upload_part in self.multipart_uploads[task.upload_id]:
                if not upload_part.finished or not upload_part.succeed:
                    break
            else:
                logger.info(f"Completing multipart upload of file {task.key_name}")

                task = self.multipart_uploads[task.upload_id][0]
                filters_req = {
                    "Bucket": task.bucket_name,
                    "Key": task.key_name,
                    "UploadId": task.upload_id,
                    "MultipartUpload": {
                        "Parts": [
                            {
                                "ETag": part.raw_response["ETag"].strip('"'),
                                "PartNumber": part.part_number,
                            }
                            for part in self.multipart_uploads[task.upload_id]
                        ]
                    },
                }

                finished_uploads = list(
                    self.execute(
                        self.get_session_client().complete_multipart_upload,
                        None,
                        raw_data=True,
                        filters_req=filters_req,
                    )
                )

                if len(finished_uploads) != 1:
                    raise ValueError(
                        f"Was not able to finish multipart upload with params {filters_req}. "
                        f"len(finished_uploads) = {len(finished_uploads)} != 1"
                    )

    def execute_s3_upload_task(self, task):
        """
        Starts uploading task thread.

        @param task: UpdateTask
        @return:
        """
        task.started = True
        if task.task_type == task.Type.FILE:
            self.thread_pool_executor.submit(self.upload_file_thread, task)
        elif task.task_type == task.Type.PART:
            self.thread_pool_executor.submit(self.upload_file_part_thread, task)
        else:
            raise ValueError(task.type)

    def upload_file_thread(self, task):
        """
        Function starts a file uploading thread
        @param task:
        @return:
        """
        try:
            self.upload_file_thread_helper(task)
        except Exception as exception_instance:
            task.finished = True
            task.succeed = False
            task.error = exception_instance

    def upload_file_thread_helper(self, task):
        """
        Uploads a complete file.

        @param task: UpdateTask with all needed info
        @return:
        """
        logger.info(f"Starting upload_file_thread for file {task.file_path}")
        with open(task.file_path, "rb") as file_handler:
            file_data = file_handler.read()

        start_time = datetime.datetime.now()
        filters_req = {
            "Bucket": task.bucket_name,
            "Key": task.key_name,
            "Body": file_data,
        }

        if task.extra_args is not None:
            filters_req.update(task.extra_args)

        if self.md5_validate:
            self.add_md5_to_request(filters_req, file_data)

        try:
            for response in self.execute(
                    self.get_session_client().put_object, None, filters_req=filters_req, raw_data=True,
                    exception_ignore_callback=lambda error_inst: "NoSuchBucket" in repr(error_inst)
            ):
                task.raw_response = response
                task.succeed = True
                break
            else:
                error_str = f"Failed to upload {task.key_name} to {task.bucket_name}"
                logger.error(error_str)
                raise RuntimeError(f"Was not able to upload, look in the logs for '{error_str}'")
        except Exception as exception_inst:
            exception_repr = repr(exception_inst)
            logger.warning(
                f"Failed to upload to s3 {filters_req} with exception {exception_repr if 'Body' not in exception_repr else 'Too large exception'}"
            )
            task.attempts.append(exception_repr)
            task.succeed = False

        task.finished = True
        end_time = datetime.datetime.now()
        logger.info(
            f"Uploaded {task.key_name}, {len(file_data)} bytes took {end_time - start_time}"
        )

    @staticmethod
    def add_md5_to_request(filters_req, file_data):
        """
        Calculate and add ContentMD5 key and value.

        @param filters_req:
        @param file_data:
        @return:
        """
        md = hashlib.md5(file_data).digest()
        content_md5_string = base64.b64encode(md).decode("utf-8")
        filters_req["ContentMD5"] = content_md5_string

    def upload_file_part_thread(self, task):
        """
        Function starts a file part uploading thread
        @param task:
        @return:
        """
        try:
            self.upload_file_part_thread_helper(task)
        except Exception as exception_instance:
            task.finished = True
            task.succeed = False
            task.error = exception_instance

    def upload_file_part_thread_helper(self, task):
        """
        Uploads part of a large file.

        @param task: UpdateTask has all the relevant information for the upload - offset, length etc.
        @return:
        """
        logger.info(
            f"Reading file {task.file_path} offset {task.offset_index}, offset_length {task.offset_length}"
        )

        with open(task.file_path, "rb") as file_handler:
            file_handler.seek(task.offset_index)
            byte_chunk = file_handler.read(task.offset_length)

        logger.info(f"Uploading {len(byte_chunk)} bytes part {task.part_number}")
        filters_req = {
            "Bucket": task.bucket_name,
            "Body": byte_chunk,
            "UploadId": task.upload_id,
            "PartNumber": task.part_number,
            "Key": task.key_name,
        }

        if task.extra_args is not None:
            filters_req.update(task.extra_args)

        if self.md5_validate:
            self.add_md5_to_request(filters_req, byte_chunk)

        start_time = datetime.datetime.now()
        try:
            for response in self.execute(
                    self.get_session_client().upload_part, None, raw_data=True, filters_req=filters_req
            ):
                task.raw_response = response
            task.succeed = True
        except Exception as exception_inst:
            logger.warning(exception_inst)
            task.succeed = False

        task.finished = True

        end_time = datetime.datetime.now()
        logger.info(
            f"Uploaded {len(byte_chunk)} bytes part {task.part_number}: took {end_time - start_time}"
        )

    # pylint: disable= too-many-positional-arguments
    def start_uploading_file_task(
            self, bucket_name, file_path, key_name, extra_args=None, metadata_callback=None
    ):
        """
        Uploads a file to S3 bucket.
        File name is not preserved.
        File can be binary.
        If file larger then file_size_multipart_limit bytes the file is being split to multipart upload.
        According to AWS recommendation in https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpuoverview.html:
        In general, when your object size reaches 100 MB, you should consider using multipart uploads
        instead of uploading the object in a single operation.

        @param bucket_name: S3 bucket name.
        @param file_path: File
        @param key_name:
        @return:
        """

        file_size = os.path.getsize(file_path)
        if file_size >= self.multipart_threshold:
            return self.start_multipart_uploading_file_task(
                bucket_name,
                file_path,
                key_name,
                extra_args=extra_args,
                metadata_callback=metadata_callback,
            )

        task_id = key_name
        task_type = UploadTask.Type.FILE

        extra_args = self.add_callback_metadata(
            file_path, extra_args, metadata_callback
        )

        task = UploadTask(
            task_id, task_type, file_path, bucket_name, key_name, extra_args=extra_args
        )
        task.start_time = datetime.datetime.now()
        return self.insert_task_into_tasks_queue(task)

    # pylint: disable= too-many-locals
    # pylint: disable= too-many-positional-arguments
    def start_multipart_uploading_file_task(
            self, bucket_name, file_path, key_name, extra_args=None, metadata_callback=None
    ):
        """
        S3 limitation:
        Part number of part being uploaded. This is a positive integer between 1 and 10,000.

        @param extra_args:
        @param bucket_name:
        @param file_path:
        @param key_name:
        @return:
        """

        if os.path.getsize(file_path) / self.multipart_chunk_size >= 100000:
            raise ValueError("Can not split file to more then 10000 parts")

        filters_req = {"Bucket": bucket_name, "Key": key_name}

        extra_args = self.add_callback_metadata(
            file_path, extra_args, metadata_callback
        )

        if extra_args is not None:
            filters_req.update(extra_args)

        logger.info(f"Creating multipart upload: {filters_req}")

        multipart_upload_ids = list(
            self.execute(
                self.get_session_client().create_multipart_upload, "UploadId", filters_req=filters_req
            )
        )

        if len(multipart_upload_ids) != 1:
            raise ValueError(
                f"Was not able to create multipart upload with params {filters_req}. "
                f"len(multipart_upload) = {len(multipart_upload_ids)} != 1"
            )

        upload_id = multipart_upload_ids[0]
        with open(file_path, "ab") as fh:
            last_position = fh.tell()
        full_chunks = last_position // self.multipart_chunk_size
        part_chunk = last_position % self.multipart_chunk_size

        self.multipart_uploads[upload_id] = []
        part_number = 0
        for part_number in range(1, full_chunks + 1):
            task_id = f"{key_name}%{part_number}"
            task = UploadTask(
                task_id, UploadTask.Type.PART, file_path, bucket_name, key_name
            )
            task.part_number = part_number
            task.offset_index = self.multipart_chunk_size * (part_number - 1)
            task.offset_length = self.multipart_chunk_size
            task.upload_id = upload_id
            self.multipart_uploads[upload_id].append(task)
            self.insert_task_into_tasks_queue(task)

        if part_chunk > 0:
            part_number += 1
            task_id = f"{key_name}%{part_number}"
            task = UploadTask(
                task_id, UploadTask.Type.PART, file_path, bucket_name, key_name
            )
            task.part_number = part_number
            task.offset_index = self.multipart_chunk_size * (part_number - 1)
            task.offset_length = self.multipart_chunk_size
            task.upload_id = upload_id
            self.multipart_uploads[upload_id].append(task)
            self.insert_task_into_tasks_queue(task)

    @staticmethod
    def add_callback_metadata(file_path, extra_args, metadata_callback):
        """
        Compose file extra args based on file path, callback function and explicit extra_args.

        :param file_path:
        :param extra_args:
        :param metadata_callback:
        :return:
        """

        if metadata_callback is None:
            return extra_args

        if extra_args is None:
            return metadata_callback(file_path)

        extra_args = copy.deepcopy(extra_args)
        extra_args.update(metadata_callback(file_path))
        return extra_args

    def insert_task_into_tasks_queue(self, task):
        """
        Retries inserting the task into the queue for 20 minutes.
        @param task:
        @return:
        """
        counter = 20 * 60 * 2
        while counter > 0:
            if self._tasks_manager_thread_keepalive is None:
                raise RuntimeError("tasks_manager_thread is dead")

            try:
                return self.tasks_queue.put(task)
            except TasksQueue.FullQueueError:
                counter -= 1
                time.sleep(0.5)

        raise TimeoutError("Timeout reached waiting to put a task into tasks queue")

    # pylint: disable= too-many-arguments
    # pylint: disable= too-many-positional-arguments
    def upload_directory(
            self,
            bucket_name,
            src_data_path,
            dst_root_key,
            extra_args=None,
            metadata_callback=None,
    ):
        """
        Recursively uploads directory contents.
        Keeps its tree structure.
        Directory's name is not preserved.

        @param bucket_name: S3 bucket name
        @param src_data_path: Directory to upload from
        @param dst_root_key: This is the root key used for files and subdirectories path compilation.
        @return: None
        """

        for src_object_name in os.listdir(src_data_path):
            src_object_full_path = os.path.join(src_data_path, src_object_name)
            new_dst_root_key = f"{dst_root_key}/{src_object_name}"
            new_dst_root_key = new_dst_root_key.strip("/")
            self.start_uploading_object(
                bucket_name,
                src_object_full_path,
                new_dst_root_key,
                keep_src_object_name=False,
                extra_args=extra_args,
                metadata_callback=metadata_callback,
            )

    def provision_bucket(self, bucket:S3Bucket):
        """
        Provision a bucket into AWS

        @param bucket:
        @return:
        """

        current_bucket = S3Bucket({})
        current_bucket.name = bucket.name
        if not self.update_bucket_information(current_bucket):
            response = self.provision_bucket_raw(bucket.region, bucket.generate_create_request())
            bucket.location = response
        else:
            if bucket.region != current_bucket.region:
                raise RuntimeError(
                    f"Provisioning bucket {bucket.name} in '{bucket.region.region_mark}' fails. "
                    f"Exists in region '{current_bucket.region.region_mark}'"
                )
        if bucket.policy is not None and \
                (
                        current_bucket.policy is None or
                        bucket.policy.convert_to_dict() != current_bucket.policy.convert_to_dict()
                ):
            self.put_bucket_policy_raw(bucket.generate_put_bucket_policy_request())

        if current_bucket.acl is None and bucket.acl is not None:
            self.put_bucket_acl_raw(bucket.generate_put_bucket_acl_request())

        self.update_bucket_information(bucket)

    def provision_bucket_raw(self, region, request_dict):
        """
        Execute raw create_bucket request.

        @param request_dict:
        @return:
        :param region:
        """
        logger.info(f"Creating S3 bucket '{request_dict}'")
        for response in self.execute(
                self.get_session_client(region=region).create_bucket, "Location", filters_req=request_dict
        ):
            return response

    def put_bucket_policy_raw(self, request_dict):
        """
        Execute raw put_bucket_policy request.

        @param request_dict:
        @return:
        """
        logger.info(f"Putting Bucket policy {request_dict}")
        for response in self.execute(
                self.get_session_client().put_bucket_policy, "ResponseMetadata", filters_req=request_dict
        ):
            return response

    def put_bucket_acl_raw(self, request_dict):
        """
        Execute raw put_bucket_acl request.

        @param request_dict:
        @return:
        """
        logger.info(f"Putting Bucket acl {request_dict}")
        for response in self.execute(
                self.get_session_client().put_bucket_acl, "ResponseMetadata", filters_req=request_dict
        ):
            return response

    def delete_objects(self, bucket, raw_objects=None):
        """
        Delete all bucket objects.

        @param bucket:
        @param raw_objects:
        @return:
        """

        if raw_objects is None:
            raw_objects = [{"Key": obj.key} for obj in self.yield_bucket_objects(bucket)]

        while len(raw_objects) != 0:
            deletion_list = raw_objects[:1000]
            request_dict = {"Bucket": bucket.name, "Delete": {"Objects": deletion_list}}
            for response in self.execute(
                    self.get_session_client().delete_objects,
                    None,
                    raw_data=True,
                    filters_req=request_dict,
            ):
                logger.info(
                    f"Deleted {len(deletion_list)} keys from bucket '{bucket.name}'"
                )
                if "Errors" in response:
                    raise RuntimeError(response)

            raw_objects = raw_objects[1000:]

    def download_file(self, bucket_name, key_path, file_path):
        """
        Download single file

        :param bucket_name:
        :param key_path:
        :param file_path:
        :return:
        """

        logger.info(f"Downloading from {bucket_name}/{key_path}")
        self.get_session_client().download_file(bucket_name, key_path, file_path)

    def copy_object_raw(self, request_dict, region=None):
        """
        Execute raw copy_object request.

        :param request_dict:
        :param region:
        :return:
        """

        logger.info(f"Copying Bucket object {request_dict}")
        for response in self.execute(
                self.get_session_client(region=region).copy_object, "CopyObjectResult", filters_req=request_dict
        ):
            return response

    def get_object_tagging_raw(self, region, request_dict):
        """
        Bucket='string',
        Key='string',
        VersionId='string',
        ExpectedBucketOwner='string',
        RequestPayer='requester'

        :param request_dict:
        :param region:
        :return:
        """

        logger.info(f"Getting object tagging{request_dict}")
        return list(self.execute(
            self.get_session_client(region=region).get_object_tagging, "TagSet", filters_req=request_dict
        ))

    def create_presigned_url(self, bucket_name, object_key, expiration_seconds=3600):
        """
        Generates a presigned URL to securely download an S3 object.

        Args:
            bucket_name (str): The name of the S3 bucket.
            object_key (str): The object's key (path/filename).
            expiration_seconds (int): Time in seconds the URL is valid for (default 1 hour).

        Returns:
            str: The presigned URL, or None if an error occurred.
        """

        url = self.get_session_client(region=Region.get_region("us-east-1")).generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket_name, 'Key': object_key},
            ExpiresIn=expiration_seconds
        )
        return url

    def get_bucket_notification_configuration(self, bucket: S3Bucket):
        """
        Download bucket key data.

        @param bucket:
        @param bucket_object:
        @return:
        """

        try:
            assert bucket.region
        except RuntimeError:
            self.update_bucket_information(bucket)

        for response in self.execute(
                self.get_session_client(region=bucket.region).get_bucket_notification_configuration,
                None,
                raw_data=True,
                filters_req={"Bucket": bucket.name},
        ):
            return response

        return None

    def provision_bucket_notification_configuration(self, bucket, dict_configuration):
        """
        Set bucket notification configuration.

        @param bucket:
        @param dict_configuration:
        @return:
        """

        assert bucket.region
        for response in self.execute(
                self.get_session_client(region=bucket.region).put_bucket_notification_configuration,
                None,
                raw_data=True,
                filters_req={"Bucket": bucket.name, "NotificationConfiguration": dict_configuration},
        ):
            return response

        raise RuntimeError(
            f"Failed to put bucket notification configuration for bucket: {bucket.name}")

    def yield_list_buckets_raw(self, region, filters_req=None):
        """
        ListBuckets "Buckets" items, page by page while iterated.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the ListBuckets request
        :return:
        """

        yield from self.yield_items_raw(self.get_session_client(region=region).list_buckets, "Buckets",
                                        filters_req=filters_req)

    def get_bucket_location_raw(self, region, filters_req=None):
        """
        GetBucketLocation response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketLocation request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_location, filters_req=filters_req)

    def get_bucket_policy_raw(self, region, filters_req=None):
        """
        GetBucketPolicy response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketPolicy request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_policy, filters_req=filters_req)

    def get_bucket_policy_status_raw(self, region, filters_req=None):
        """
        GetBucketPolicyStatus response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketPolicyStatus request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_policy_status, filters_req=filters_req)

    def get_public_access_block_raw(self, region, filters_req=None):
        """
        GetPublicAccessBlock response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetPublicAccessBlock request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_public_access_block, filters_req=filters_req)

    def get_bucket_acl_raw(self, region, filters_req=None):
        """
        GetBucketAcl response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketAcl request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_acl, filters_req=filters_req)

    def get_bucket_encryption_raw(self, region, filters_req=None):
        """
        GetBucketEncryption response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketEncryption request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_encryption, filters_req=filters_req)

    def get_bucket_versioning_raw(self, region, filters_req=None):
        """
        GetBucketVersioning response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketVersioning request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_versioning, filters_req=filters_req)

    def get_bucket_lifecycle_configuration_raw(self, region, filters_req=None):
        """
        GetBucketLifecycleConfiguration response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketLifecycleConfiguration request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_lifecycle_configuration,
                             filters_req=filters_req)

    def get_bucket_replication_raw(self, region, filters_req=None):
        """
        GetBucketReplication response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketReplication request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_replication, filters_req=filters_req)

    def get_bucket_notification_configuration_raw(self, region, filters_req=None):
        """
        GetBucketNotificationConfiguration response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketNotificationConfiguration request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_notification_configuration,
                             filters_req=filters_req)

    def get_bucket_logging_raw(self, region, filters_req=None):
        """
        GetBucketLogging response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketLogging request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_logging, filters_req=filters_req)

    def get_bucket_tagging_raw(self, region, filters_req=None):
        """
        GetBucketTagging response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketTagging request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_tagging, filters_req=filters_req)

    def get_bucket_cors_raw(self, region, filters_req=None):
        """
        GetBucketCors response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketCors request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_cors, filters_req=filters_req)

    def get_bucket_website_configuration_raw(self, region, filters_req=None):
        """
        GetBucketWebsite response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketWebsite request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_website, filters_req=filters_req)

    def get_bucket_ownership_controls_raw(self, region, filters_req=None):
        """
        GetBucketOwnershipControls response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetBucketOwnershipControls request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_bucket_ownership_controls,
                             filters_req=filters_req)

    def get_object_lock_configuration_raw(self, region, filters_req=None):
        """
        GetObjectLockConfiguration response without ResponseMetadata.
        Errors raised at once as AWSAPIError.

        :param region:
        :param filters_req: the GetObjectLockConfiguration request
        :return:
        """

        return self.call_raw(self.get_session_client(region=region).get_object_lock_configuration,
                             filters_req=filters_req)
