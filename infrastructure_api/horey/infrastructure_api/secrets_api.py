"""
Standard.

"""
import os
import tempfile
from pathlib import Path

from horey.aws_api.base_entities.region import Region
from horey.h_logger import get_logger
from horey.infrastructure_api.secrets_api_configuration_policy import SecretsAPIConfigurationPolicy

from horey.infrastructure_api.environment_api import EnvironmentAPI

logger = get_logger()


class SecretsAPI:
    """
    Manage ECS.

    """

    def __init__(self, configuration: SecretsAPIConfigurationPolicy, environment_api: EnvironmentAPI):
        self.configuration = configuration
        self.environment_api = environment_api

    @property
    def region(self):
        try:
            return Region.get_region(self.configuration.region)
        except self.configuration.UndefinedValueError:
            return self.environment_api.region

    def get_secret_file(self, secret_name: str, file_path: Path):
        """
        Get secret file from AWS Secrets Manager

        :param secret_name:
        :param file_path:
        :return:
        """

        logger.info(f"Downloading secret {secret_name} to {file_path}")
        return self.environment_api.aws_api.get_secret_file(secret_name, file_path, region=self.region)

    def get_secret(self, secret_name: str, ignore_missing=False):
        """
        Get secret string from AWS Secrets Manager

        :param ignore_missing:
        :param secret_name:
        :return:
        """

        logger.info(f"Downloading secret {secret_name}")
        return self.environment_api.aws_api.get_secret_value(secret_name, region=self.region, ignore_missing=ignore_missing)

    def download_secret_file(self, secret_name: str, file_path: Path, overwrite: bool = False) -> Path:
        """
        Download a secret string to a file readable by its owner only (0600). An existing file is checked
        before the secret is read: nothing is downloaded when it exists and overwrite is not set.

        :param secret_name:
        :param file_path: absolute path, missing directories are created.
        :param overwrite: replace an existing file.
        :return: file_path
        """

        if not file_path.is_absolute():
            raise ValueError(f"Absolute file path expected: {file_path}")
        if file_path.is_dir():
            raise IsADirectoryError(f"{file_path} is a directory")
        if file_path.exists() and not overwrite:
            raise FileExistsError(f"{file_path} exists, pass overwrite=True to replace it")

        logger.info(f"Downloading secret {secret_name} to {file_path}")
        self.write_private_file(file_path, self.get_secret(secret_name), overwrite=overwrite)
        return file_path

    @staticmethod
    def write_private_file(file_path: Path, contents: str, overwrite: bool = False) -> None:
        """
        Write a file readable by its owner only (0600), atomically: a temporary file in the same directory,
        created 0600, replaces the destination. The contents are never readable by others, even partially.

        :param file_path: absolute path.
        :param contents:
        :param overwrite: replace an existing file.
        :return:
        """

        if not file_path.is_absolute():
            raise ValueError(f"Absolute file path expected: {file_path}")
        if file_path.is_dir():
            raise IsADirectoryError(f"{file_path} is a directory")
        if file_path.exists() and not overwrite:
            raise FileExistsError(f"{file_path} exists, pass overwrite=True to replace it")

        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, tmp_file_path = tempfile.mkstemp(dir=file_path.parent, prefix=f".{file_path.name}.")
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as file_handler:
                file_handler.write(contents)
                file_handler.flush()
                os.fsync(file_handler.fileno())
            os.replace(tmp_file_path, file_path)
        except BaseException:
            Path(tmp_file_path).unlink(missing_ok=True)
            raise
