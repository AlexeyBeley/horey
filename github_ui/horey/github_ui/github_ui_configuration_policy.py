"""
GitHub UI configuration policy. Configured from environment variables only (prefix GITHUB_UI_).
"""

from horey.configuration_policy.configuration_policy import ConfigurationPolicy
from horey.github_api.github_api_configuration_policy import GithubAPIConfigurationPolicy
from horey.h_logger import get_logger

# pylint: disable=missing-function-docstring, too-many-instance-attributes

logger = get_logger()


class GithubUIConfigurationPolicy(ConfigurationPolicy):
    """
    Main class.

    Environment variables are prefixed with GITHUB_UI_, e.g. GITHUB_UI_GITHUB_OWNER=org-horey,
    GITHUB_UI_PORT=8080. Values arrive as strings: the setters convert and validate them.
    github_pat and control_token are secrets: they never appear in repr/str, print or errors.
    """

    ENVIRON_ATTRIBUTE_PREFIX = "github_ui_"

    REQUIRED_ATTRIBUTES = ("github_owner", "github_pat", "control_token")
    SECRET_ATTRIBUTES = ("github_pat", "control_token")
    MIN_CONTROL_TOKEN_LENGTH = 16
    MIN_REFRESH_INTERVAL_SECONDS = 5

    def __init__(self):
        super().__init__()
        self._github_owner = None
        self._github_pat = None
        self._control_token = None
        self._host = "0.0.0.0"
        self._port = 8080
        self._allowed_hosts = ["127.0.0.1", "localhost"]
        self._refresh_interval_seconds = 10
        self._github_timeout_seconds = 5
        self._max_parallel_requests = 8
        self._page_poll_seconds = 5
        self._max_items = 200

    @staticmethod
    def environ_name(attribute_name: str) -> str:
        """
        Environment variable name of an attribute.

        :param attribute_name: e.g. github_pat
        :return: e.g. GITHUB_UI_GITHUB_PAT
        """

        return f"{GithubUIConfigurationPolicy.ENVIRON_ATTRIBUTE_PREFIX}{attribute_name}".upper()

    def _set_attribute_value(self, attribute_name, attribute_value, ignore_undefined=False):
        """
        Unknown GITHUB_UI_* variables (e.g. GITHUB_UI_HOST_PORT used by the Makefile on the host) are ignored.

        :param attribute_name:
        :param attribute_value:
        :param ignore_undefined:
        :return:
        """

        super()._set_attribute_value(attribute_name, attribute_value, ignore_undefined=True)

    def missing_required(self) -> list[str]:
        """
        Environment variable names of the required values that are not set.

        :return:
        """

        return [self.environ_name(name) for name in self.REQUIRED_ATTRIBUTES if getattr(self, f"_{name}") is None]

    def validate(self):
        """
        Raise ValueError naming the missing required environment variables (never their values).

        :return:
        """

        missing = self.missing_required()
        if missing:
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    def safe_dict(self) -> dict:
        """
        Values that may be shown or logged: the secrets are replaced by "***" or None.

        :return:
        """

        ret = {}
        for key in self.__dict__:
            if not key.startswith("_") or key == "_configuration_file_full_path":
                continue
            name = key[1:]
            value = getattr(self, key)
            if name in self.SECRET_ATTRIBUTES:
                value = None if value is None else "***"
            ret[name] = value
        return ret

    def __repr__(self):
        return f"{self.__class__.__name__}({self.safe_dict()})"

    def __str__(self):
        return self.__repr__()

    def print(self):
        for key, value in self.safe_dict().items():
            print(f"{key}: {value}")

    def make_github_api_configuration(self) -> GithubAPIConfigurationPolicy:
        """
        GithubAPI configuration with owner and pat.

        :return:
        """

        self.validate()
        configuration = GithubAPIConfigurationPolicy()
        configuration.owner = self.github_owner
        configuration.pat = self.github_pat
        return configuration

    @staticmethod
    def _to_int(name, value, minimum, maximum=None) -> int:
        try:
            ret = int(value)
        except (TypeError, ValueError) as error:
            raise ValueError(f"{name} must be an integer") from error
        if ret < minimum or (maximum is not None and ret > maximum):
            raise ValueError(f"{name} must be between {minimum} and {maximum if maximum is not None else 'inf'}, "
                             f"received {ret}")
        return ret

    @staticmethod
    def _to_secret(name, value, min_length=1) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
        value = value.strip()
        if len(value) < min_length:
            raise ValueError(f"{name} must be at least {min_length} characters")
        return value

    @property
    def github_owner(self):
        """
        GitHub organisation.

        :return:
        """

        return self._github_owner

    @github_owner.setter
    def github_owner(self, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("github_owner must be a non empty string")
        self._github_owner = value.strip()

    @property
    def github_pat(self):
        """
        Read-only GitHub token (Actions: read). Secret.

        :return:
        """

        return self._github_pat

    @github_pat.setter
    def github_pat(self, value):
        self._github_pat = self._to_secret("github_pat", value)

    @property
    def control_token(self):
        """
        Shared secret required by the mutating HTTP requests. Secret.

        :return:
        """

        return self._control_token

    @control_token.setter
    def control_token(self, value):
        self._control_token = self._to_secret("control_token", value, self.MIN_CONTROL_TOKEN_LENGTH)

    @property
    def host(self):
        return self._host

    @host.setter
    def host(self, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("host must be a non empty string")
        self._host = value.strip()

    @property
    def port(self):
        return self._port

    @port.setter
    def port(self, value):
        self._port = self._to_int("port", value, 1, 65535)

    @property
    def allowed_hosts(self):
        """
        Allowed Host header names, lower case, without port.

        :return:
        """

        return self._allowed_hosts

    @allowed_hosts.setter
    def allowed_hosts(self, value):
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, (list, tuple)):
            raise ValueError("allowed_hosts must be a comma separated string or a list")
        hosts = [str(host).strip().lower() for host in value if str(host).strip()]
        if not hosts:
            raise ValueError("allowed_hosts must not be empty")
        self._allowed_hosts = hosts

    @property
    def refresh_interval_seconds(self):
        return self._refresh_interval_seconds

    @refresh_interval_seconds.setter
    def refresh_interval_seconds(self, value):
        self._refresh_interval_seconds = self._to_int("refresh_interval_seconds", value,
                                                      self.MIN_REFRESH_INTERVAL_SECONDS)

    @property
    def github_timeout_seconds(self):
        return self._github_timeout_seconds

    @github_timeout_seconds.setter
    def github_timeout_seconds(self, value):
        self._github_timeout_seconds = self._to_int("github_timeout_seconds", value, 1, 120)

    @property
    def max_parallel_requests(self):
        return self._max_parallel_requests

    @max_parallel_requests.setter
    def max_parallel_requests(self, value):
        self._max_parallel_requests = self._to_int("max_parallel_requests", value, 1, 64)

    @property
    def page_poll_seconds(self):
        return self._page_poll_seconds

    @page_poll_seconds.setter
    def page_poll_seconds(self, value):
        self._page_poll_seconds = self._to_int("page_poll_seconds", value, 1, 3600)

    @property
    def max_items(self):
        return self._max_items

    @max_items.setter
    def max_items(self, value):
        self._max_items = self._to_int("max_items", value, 1, 10000)
