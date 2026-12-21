"""
Read-only inspection of Lambda functions, Lambda@Edge included: configuration (environment variable names only),
versions and the source code of zip-packaged functions.
"""

import io
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any

from horey.aws_api.base_entities.region import Region
from horey.infrastructure_api.inspection_api import InspectionAPI


class LambdaInspectionAPI(InspectionAPI):
    """
    Lambda functions of any region. Lambda@Edge functions live in us-east-1.

    Reading the code: lambda:GetFunction returns a pre-signed S3 URL of the code zip (valid 10 minutes). The zip is
    downloaded with that URL (no IAM s3 action), unzipped in memory, and only the text of the source files is
    returned, credentials scrubbed. The URL is a credential: it is never returned or logged.
    """

    AWS_OPERATIONS = {"lambda": {"get_function": "lambda:GetFunction",
                                 "list_versions_by_function": "lambda:ListVersionsByFunction",
                                 "get_function_configuration": "lambda:GetFunctionConfiguration"}}

    LAMBDA_EDGE_REGION = "us-east-1"
    MAX_CODE_ZIP_BYTES = 2 * 1024 * 1024
    CODE_DOWNLOAD_TIMEOUT_SECONDS = 10
    CODE_FILE_SUFFIXES = (".js", ".mjs", ".cjs", ".py", ".json")
    MAX_CODE_FILES = 25
    MAX_CODE_CHARS = 200000
    # Where a GetFunction code location may point.
    CODE_LOCATION_SCHEMES = ("https",)
    CODE_LOCATION_HOST_SUFFIXES = (".amazonaws.com",)

    def resolve(self, function_name_or_arn: str, region: str = "") -> tuple[str, Region]:
        """
        The function name/ARN to send and its region: the region argument, else the ARN region, else us-east-1 for a
        Lambda@Edge replica name ("us-east-1.<name>": the replicas are read through the us-east-1 function), else the
        environment region.

        :param function_name_or_arn: name, "name:qualifier", ARN or qualified ARN
        :param region:
        :return: FunctionName, region
        """

        value = function_name_or_arn.strip()
        edge_prefix = f"{self.LAMBDA_EDGE_REGION}."
        if value.startswith("arn:"):
            parts = value.split(":")
            if len(parts) >= 7 and parts[6].startswith(edge_prefix):
                parts[3] = self.LAMBDA_EDGE_REGION
                parts[6] = parts[6].removeprefix(edge_prefix)
                return ":".join(parts), self.get_region(region or self.LAMBDA_EDGE_REGION)
            return value, self.get_region(region or parts[3])
        if value.startswith(edge_prefix):
            return value.removeprefix(edge_prefix), self.get_region(region or self.LAMBDA_EDGE_REGION)
        return value, self.get_region(region)

    def redact_configuration(self, configuration: dict[str, Any]) -> dict[str, Any]:
        """
        Function configuration with every environment variable value redacted (names kept) and secrets scrubbed.
        """

        environment = configuration.get("Environment") or {}
        if environment.get("Variables"):
            environment["Variables"] = {name: self.REDACTED for name in environment["Variables"]}
        return self.redact(configuration)

    @staticmethod
    def request(function_name: str, qualifier: str = "") -> dict[str, Any]:
        """
        FunctionName / Qualifier request.
        """

        return {"FunctionName": function_name, **({"Qualifier": qualifier} if qualifier else {})}

    def get_function(self, function_name_or_arn: str, qualifier: str = "", region: str = "") -> dict[str, Any]:
        """
        Function configuration: runtime, handler, role, memory, timeout, code size and SHA-256, layers, version,
        state; environment variable names only.

        :param function_name_or_arn: see resolve
        :param qualifier: version or alias, empty - $LATEST (or the qualifier in the ARN)
        :param region: see resolve
        :return: GetFunctionConfiguration response
        """

        function_name, region = self.resolve(function_name_or_arn, region)
        return self.redact_configuration(self.aws_api.lambda_client.get_function_configuration_raw(
            region, self.request(function_name, qualifier)))

    def list_versions(self, function_name_or_arn: str, region: str = "",
                      limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
        """
        Published versions, newest first ($LATEST first). All the pages are read to sort them.

        :param function_name_or_arn: see resolve, unqualified
        :param region: see resolve
        :param limit:
        :return: ListVersionsByFunction items (environment variable names only), truncated
        """

        function_name, region = self.resolve(function_name_or_arn, region)
        versions = list(self.aws_api.lambda_client.yield_list_versions_by_function_raw(
            region, {"FunctionName": function_name}))
        versions.sort(key=lambda version: (0, 0) if version.get("Version") == "$LATEST" else
                      (1, -int(version["Version"])) if str(version.get("Version")).isdigit() else (2, 0))
        limit = self.clamp_limit(limit)
        return [self.redact_configuration(version) for version in versions[:limit]], len(versions) > limit

    def download_code(self, location: str, function_name: str) -> bytes:
        """
        The code zip at a GetFunction code location, at most MAX_CODE_ZIP_BYTES.
        Errors never contain the location (a pre-signed URL).

        :param location: Code.Location
        :param function_name: for the error messages
        :return:
        """

        parsed = urllib.parse.urlsplit(location)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in self.CODE_LOCATION_SCHEMES or not host.endswith(self.CODE_LOCATION_HOST_SUFFIXES):
            raise ValueError(f"Unexpected code location of {function_name}: {parsed.scheme}://{host}")
        failure = None
        try:
            # The location was checked above: an AWS (S3) https URL, no file:// or other scheme.
            with urllib.request.urlopen(location, timeout=self.CODE_DOWNLOAD_TIMEOUT_SECONDS) as response:  # nosec B310
                data = response.read(self.MAX_CODE_ZIP_BYTES + 1)
        except urllib.error.HTTPError as error_inst:
            failure = f"HTTP {error_inst.code}"
        except (urllib.error.URLError, OSError, ValueError) as error_inst:
            failure = type(error_inst).__name__
        if failure:
            # Not chained: the original exception text may contain the pre-signed URL.
            raise RuntimeError(f"Downloading the code of {function_name} failed: {failure}") from None
        if len(data) > self.MAX_CODE_ZIP_BYTES:
            raise ValueError(f"The code zip of {function_name} is larger than {self.MAX_CODE_ZIP_BYTES} bytes")
        return data

    def extract_text_files(self, data: bytes, max_chars: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
        """
        The source files of a code zip, shallowest first: text, credentials scrubbed, cut to max_chars.

        :param data: zip bytes
        :param max_chars: per file
        :return: [{"Name", "Size", "Text", "Truncated"}], skipped counts {"NonText", "Dependencies", "OverFileLimit"}
        """

        try:
            archive = zipfile.ZipFile(io.BytesIO(data))  # pylint: disable= consider-using-with
        except zipfile.BadZipFile as error_inst:
            raise ValueError(f"The function code is not a valid zip: {error_inst}") from None
        files: list[dict[str, Any]] = []
        skipped = {"NonText": 0, "Dependencies": 0, "OverFileLimit": 0}
        with archive:
            entries = sorted((entry for entry in archive.infolist() if not entry.is_dir()),
                             key=lambda entry: (entry.filename.count("/"), entry.filename))
            for entry in entries:
                if not entry.filename.lower().endswith(self.CODE_FILE_SUFFIXES):
                    skipped["NonText"] += 1
                elif "node_modules/" in f"/{entry.filename}":
                    skipped["Dependencies"] += 1
                elif len(files) == self.MAX_CODE_FILES:
                    skipped["OverFileLimit"] += 1
                else:
                    # Read at most max_chars * 4 bytes (UTF-8): the archive may hold a zip bomb.
                    with archive.open(entry) as file:
                        raw = file.read(max_chars * 4 + 1)
                    text = self.scrub_text(raw.decode("utf-8", errors="replace"))
                    files.append({"Name": entry.filename, "Size": entry.file_size, "Text": text[:max_chars],
                                  "Truncated": len(text) > max_chars or entry.file_size > len(raw)})
        return files, skipped

    def get_function_code(self, function_name_or_arn: str, qualifier: str = "", region: str = "",
                          max_chars: int = 20000) -> dict[str, Any]:
        """
        Source code of a zip-packaged function: the *.js, *.mjs, *.cjs, *.py, *.json files outside node_modules
        (MAX_CODE_FILES, shallowest first), each cut to max_chars, credentials scrubbed. Never the zip or the
        pre-signed URL.

        :param function_name_or_arn: see resolve
        :param qualifier: version or alias
        :param region: see resolve
        :param max_chars: per file, 1-MAX_CODE_CHARS
        :return: {"Configuration", "Files", "SkippedFiles"}
        """

        function_name, region = self.resolve(function_name_or_arn, region)
        response = self.aws_api.lambda_client.get_function_raw(region, self.request(function_name, qualifier))
        configuration = self.redact_configuration(response.get("Configuration") or {})
        code = response.get("Code") or {}
        if code.get("RepositoryType") != "S3" or not code.get("Location"):
            raise ValueError(f"{function_name} is a container image function ({code.get('ImageUri')}): "
                             f"no code zip to read")
        if (configuration.get("CodeSize") or 0) > self.MAX_CODE_ZIP_BYTES:
            raise ValueError(f"The code zip of {function_name} is {configuration['CodeSize']} bytes, larger than "
                             f"{self.MAX_CODE_ZIP_BYTES} bytes")
        files, skipped = self.extract_text_files(self.download_code(code["Location"], function_name),
                                                 max(1, min(int(max_chars), self.MAX_CODE_CHARS)))
        return {"Configuration": configuration, "Files": files, "SkippedFiles": skipped}
