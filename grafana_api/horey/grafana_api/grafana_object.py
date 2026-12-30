"""
Parent module for all grafana objects
"""

import hashlib
import re

from horey.common_utils.common_utils import CommonUtils
from horey.h_logger import get_logger

logger = get_logger()


class GrafanaObject:
    """
    Parent class for all grafana objects
    """

    MAX_UID_LENGTH = 40
    UID_REGEX = re.compile(r"^[a-zA-Z0-9\-_]+$")

    def __init__(self):
        self.dict_src = {}

    @staticmethod
    def validate_uid(uid: str, description: str = "uid") -> None:
        """
        Grafana uid (metadata.name), safe to put in a request path: at most 40 characters of [a-zA-Z0-9-_].

        :param uid:
        :param description: for the error
        :return: None, raises ValueError
        """

        if not isinstance(uid, str) or len(uid) > GrafanaObject.MAX_UID_LENGTH or GrafanaObject.UID_REGEX.fullmatch(uid) is None:
            raise ValueError(f"Invalid {description} {uid!r}: expected at most {GrafanaObject.MAX_UID_LENGTH} characters "
                             f"matching {GrafanaObject.UID_REGEX.pattern}")

    @staticmethod
    def generate_uid(*parts: str) -> str:
        """
        Deterministic uid for metadata.name: the parts joined with "-", lower case, every run of characters other
        than [a-z0-9] replaced with "-". Longer than 40 characters: cut to 31 and suffixed with a hash of the full
        value. Valid as a Grafana uid and as a Kubernetes label value.
        E.g. generate_uid("Folder Horey", "Rule 1") == "folder-horey-rule-1"

        :param parts:
        :return:
        """

        uid = re.sub(r"[^a-z0-9]+", "-", "-".join(str(part) for part in parts).lower()).strip("-")
        if not uid:
            raise ValueError(f"Can not generate a uid from {parts!r}: no letters or digits")
        if len(uid) > GrafanaObject.MAX_UID_LENGTH:
            uid = f"{uid[:31].rstrip('-')}-{hashlib.sha256(uid.encode('utf-8')).hexdigest()[:8]}"
        return uid

    def init_values(self, dict_src, options):
        """
        Init object values from raw server response
        @param dict_src:
        @param options:
        @return:
        """
        bugs = []
        for key, value in dict_src.items():
            self.dict_src[key] = value
            if key not in options:
                logger.warning(f"{key} is not in options, using self.init_default")
                self.init_default(key, value)
                bugs.append(key)
                continue
            options[key](key, value)
        if bugs:
            str_error = "\n".join([f'"{key}": self.init_default,' for key in bugs])
            logger.warning(str_error)

    def generate_create_request(self):
        """
        Each object will generate its request
        @return:
        """
        raise NotImplementedError()

    def init_default(self, key, value):
        """
        Default key/value initiation
        @param key:
        @param value:
        @return:
        """
        key = CommonUtils.camel_case_to_snake_case(key)
        setattr(self, key, value)
