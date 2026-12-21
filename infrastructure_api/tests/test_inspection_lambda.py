"""
Read-only Lambda inspection tools: configuration without environment values, versions, source code. AWS stubbed with
botocore Stubber; the code zip is served from memory by a local http.server (no network).
"""

import http.server
import io
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from inspection_stubs import (StubbedAWS, call, call_error, fixture_aws,  # pylint: disable= unused-import
                              fixture_mcp_server)
from mcp.server.mcpserver import MCPServer

from horey.infrastructure_api.lambda_inspection_api import LambdaInspectionAPI
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring

FUNCTION_ARN = "arn:aws:lambda:us-east-1:000000000000:function:headers-horey"
SIGNATURE = "X-Amz-Signature=signature-horey-0123456789"


def configuration(version: str = "$LATEST", code_size: int = 1000, **extra: Any) -> dict[str, Any]:
    return {"FunctionName": "headers-horey", "FunctionArn": f"{FUNCTION_ARN}:{version}", "Runtime": "nodejs20.x",
            "Role": "arn:aws:iam::000000000000:role/role-horey", "Handler": "index.handler", "CodeSize": code_size,
            "Timeout": 5, "MemorySize": 128, "LastModified": "2026-12-16T10:00:00.000+0000",
            "CodeSha256": f"sha-{version}", "Version": version, "State": "Active",
            "Environment": {"Variables": {"DB_PASSWORD": "password-horey", "STAGE": "development-horey"}},
            "Layers": [{"Arn": "arn:aws:lambda:us-east-1:000000000000:layer:layer-horey:2", "CodeSize": 10}],
            **extra}


def code_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class CodeServer:
    """
    Serves byte strings by path on 127.0.0.1, 404 for others.
    """

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        files = self.files

        class Handler(http.server.BaseHTTPRequestHandler):  # pylint: disable= missing-class-docstring
            def do_GET(self) -> None:  # pylint: disable= invalid-name, missing-function-docstring
                content = files.get(self.path.split("?", 1)[0])
                self.send_response(200 if content is not None else 404)
                self.send_header("Content-Length", str(len(content or b"")))
                self.end_headers()
                self.wfile.write(content or b"")

            def log_message(self, *args: Any) -> None:  # pylint: disable= arguments-differ
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}{path}?{SIGNATURE}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(name="code_server")
def fixture_code_server(monkeypatch: pytest.MonkeyPatch) -> Any:
    """
    Local code server; LambdaInspectionAPI accepts http://127.0.0.1 code locations.
    """

    for name in ["http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setattr(LambdaInspectionAPI, "CODE_LOCATION_SCHEMES", ("http",))
    monkeypatch.setattr(LambdaInspectionAPI, "CODE_LOCATION_HOST_SUFFIXES", ("127.0.0.1",))
    server = CodeServer()
    yield server
    server.stop()


@pytest.fixture(name="mcp_server_eu")
def fixture_mcp_server_eu(tmp_path: Path) -> MCPServer:
    """
    MCP server whose only configuration is in eu-west-1.
    """

    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    (configurations_dir_path / "infrastructure_api_configuration_eu_horey.json").write_text(json.dumps(
        {"region": "eu-west-1", "data_directory_path": str(tmp_path / "data")}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    return mcp_server


def add_get_function(aws: StubbedAWS, location: str, code_size: int = 1000, qualifier: str = "") -> None:
    request = {"FunctionName": FUNCTION_ARN, **({"Qualifier": qualifier} if qualifier else {})}
    aws.add("lambda", "get_function", {"Configuration": configuration(code_size=code_size),
                                       "Code": {"RepositoryType": "S3", "Location": location}},
            expected_params=request)


# ---- configuration, versions ----

@pytest.mark.unit
def test_lambda_get_function_environment_names_only(aws: StubbedAWS, mcp_server_eu: MCPServer) -> None:
    aws.add("lambda", "get_function_configuration", configuration("7"),
            expected_params={"FunctionName": f"{FUNCTION_ARN}:7"})
    result = call(mcp_server_eu, "lambda_get_function", {"function_name_or_arn": f"{FUNCTION_ARN}:7"})
    assert aws.regions[-1] == ("lambda", "us-east-1")
    assert result["environment_variable_names"] == ["DB_PASSWORD", "STAGE"]
    assert result["runtime"] == "nodejs20.x" and result["version"] == "7" and result["code_sha256"] == "sha-7"
    assert result["layers"] == [{"arn": "arn:aws:lambda:us-east-1:000000000000:layer:layer-horey:2", "code_size": 10}]
    dumped = json.dumps(result)
    assert "password-horey" not in dumped and "development-horey" not in dumped


@pytest.mark.unit
@pytest.mark.parametrize("arguments, expected_name, expected_region", [
    ({"function_name_or_arn": "us-east-1.headers-horey"}, "headers-horey", "us-east-1"),
    ({"function_name_or_arn": "arn:aws:lambda:eu-west-1:000000000000:function:us-east-1.headers-horey:7"},
     "arn:aws:lambda:us-east-1:000000000000:function:headers-horey:7", "us-east-1"),
    ({"function_name_or_arn": "headers-horey"}, "headers-horey", "eu-west-1"),
    ({"function_name_or_arn": "headers-horey", "region": "ap-south-1"}, "headers-horey", "ap-south-1")])
def test_lambda_get_function_region(aws: StubbedAWS, mcp_server_eu: MCPServer, arguments: dict[str, Any],
                                    expected_name: str, expected_region: str) -> None:
    aws.add("lambda", "get_function_configuration", configuration(), expected_params={"FunctionName": expected_name})
    call(mcp_server_eu, "lambda_get_function", arguments)
    assert aws.regions[-1] == ("lambda", expected_region)


@pytest.mark.unit
def test_lambda_get_function_qualifier_and_not_found(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("lambda", "get_function_configuration", configuration("3"),
            expected_params={"FunctionName": "headers-horey", "Qualifier": "3"})
    assert call(mcp_server, "lambda_get_function", {"function_name_or_arn": "headers-horey",
                                                    "qualifier": "3"})["version"] == "3"
    aws.error("lambda", "get_function_configuration", "ResourceNotFoundException", "Function not found", 404)
    text = call_error(mcp_server, "lambda_get_function", {"function_name_or_arn": "missing-horey"})
    assert "ResourceNotFoundException (not_found) calling lambda get_function_configuration" in text


@pytest.mark.unit
def test_lambda_list_versions_paginated_newest_first(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    aws.add("lambda", "list_versions_by_function", {"Versions": [configuration("$LATEST"), configuration("1"),
                                                                 configuration("2")], "NextMarker": "marker-horey"},
            expected_params={"FunctionName": "headers-horey"})
    aws.add("lambda", "list_versions_by_function", {"Versions": [configuration("10")]},
            expected_params={"FunctionName": "headers-horey", "Marker": "marker-horey"})
    result = call(mcp_server, "lambda_list_versions", {"function_name_or_arn": "headers-horey", "limit": 3})
    assert [item["version"] for item in result["items"]] == ["$LATEST", "10", "2"] and result["truncated"] is True
    assert "password-horey" not in json.dumps(result)


# ---- code ----

@pytest.mark.unit
def test_lambda_get_function_code(aws: StubbedAWS, mcp_server: MCPServer, code_server: CodeServer) -> None:
    code_server.files["/code.zip"] = code_zip({
        "index.mjs": b"export const handler = async (event) => {\n"
                     b"  const apiKey = 'apikey-horey-value';\n"
                     b"  event.Records[0].cf.response.headers['x-frame-options'] = [{value: 'DENY'}];\n};\n",
        "package.json": b'{"name": "headers-horey"}', "logo.png": b"\x89PNG\r\n\x1a\n" + bytes(100),
        "lib/big.js": b"x" * 500, "node_modules/dependency-horey/index.js": b"module.exports = 1;"})
    location = code_server.url("/code.zip")
    add_get_function(aws, location, qualifier="7")
    result = call(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN, "qualifier": "7",
                                                           "max_chars": 200})
    files = {item["name"]: item for item in result["files"]}
    assert list(files) == ["index.mjs", "package.json", "lib/big.js"]
    assert "x-frame-options" in files["index.mjs"]["text"] and files["index.mjs"]["truncated"] is False
    assert "apikey-horey-value" not in files["index.mjs"]["text"]
    assert files["lib/big.js"]["truncated"] is True and len(files["lib/big.js"]["text"]) == 200
    assert files["lib/big.js"]["size"] == 500
    assert result["skipped_files"] == {"non_text": 1, "dependencies": 1, "over_file_limit": 0}
    assert result["function"]["environment_variable_names"] == ["DB_PASSWORD", "STAGE"]
    dumped = json.dumps(result)
    for secret in [location, SIGNATURE, "signature-horey", "password-horey", "PNG"]:
        assert secret not in dumped


@pytest.mark.unit
def test_lambda_get_function_code_file_limit(aws: StubbedAWS, mcp_server: MCPServer, code_server: CodeServer,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(LambdaInspectionAPI, "MAX_CODE_FILES", 2)
    code_server.files["/code.zip"] = code_zip({"c/deep.py": b"c", "a.py": b"a", "b.py": b"b"})
    add_get_function(aws, code_server.url("/code.zip"))
    result = call(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN})
    assert [item["name"] for item in result["files"]] == ["a.py", "b.py"]
    assert result["skipped_files"]["over_file_limit"] == 1


@pytest.mark.unit
def test_lambda_get_function_code_oversize_rejected(aws: StubbedAWS, mcp_server: MCPServer, code_server: CodeServer,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    add_get_function(aws, code_server.url("/code.zip"), code_size=3 * 1024 * 1024)
    text = call_error(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN})
    assert "larger than 2097152 bytes" in text and SIGNATURE not in text

    # CodeSize under the limit but a larger download: the download is cut.
    monkeypatch.setattr(LambdaInspectionAPI, "MAX_CODE_ZIP_BYTES", 100)
    code_server.files["/code.zip"] = code_zip({"index.js": bytes(range(256)) * 10})
    add_get_function(aws, code_server.url("/code.zip"), code_size=50)
    text = call_error(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN})
    assert "larger than 100 bytes" in text and SIGNATURE not in text


@pytest.mark.unit
def test_lambda_get_function_code_download_failure_hides_the_url(aws: StubbedAWS, mcp_server: MCPServer,
                                                                 code_server: CodeServer) -> None:
    add_get_function(aws, code_server.url("/missing.zip"))
    text = call_error(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN})
    assert "Downloading the code of" in text and "HTTP 404" in text
    assert SIGNATURE not in text and "/missing.zip" not in text


@pytest.mark.unit
def test_lambda_get_function_code_refuses_unexpected_locations(aws: StubbedAWS, mcp_server: MCPServer) -> None:
    add_get_function(aws, f"http://169.254.169.254/latest/meta-data?{SIGNATURE}")
    text = call_error(mcp_server, "lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN})
    assert "Unexpected code location" in text and SIGNATURE not in text
    aws.add("lambda", "get_function", {"Configuration": configuration(),
                                       "Code": {"RepositoryType": "ECR", "ImageUri": "repo-horey:1"}})
    assert "container image function" in call_error(mcp_server, "lambda_get_function_code",
                                                     {"function_name_or_arn": FUNCTION_ARN})


@pytest.mark.unit
def test_lambda_get_function_code_invalid_zip(aws: StubbedAWS, mcp_server: MCPServer, code_server: CodeServer) -> None:
    code_server.files["/code.zip"] = b"not a zip"
    add_get_function(aws, code_server.url("/code.zip"))
    assert "not a valid zip" in call_error(mcp_server, "lambda_get_function_code",
                                           {"function_name_or_arn": FUNCTION_ARN})


@pytest.mark.unit
@pytest.mark.parametrize("tool_name, arguments, operation", [
    ("lambda_get_function", {"function_name_or_arn": FUNCTION_ARN}, "get_function_configuration"),
    ("lambda_list_versions", {"function_name_or_arn": FUNCTION_ARN}, "list_versions_by_function"),
    ("lambda_get_function_code", {"function_name_or_arn": FUNCTION_ARN}, "get_function")])
def test_lambda_access_denied(aws: StubbedAWS, mcp_server: MCPServer, tool_name: str, arguments: dict[str, Any],
                              operation: str) -> None:
    aws.error("lambda", operation, "AccessDeniedException", "User: role-horey is not authorized", 403)
    text = call_error(mcp_server, tool_name, arguments)
    assert "AccessDeniedException (access_denied)" in text and "is not authorized" in text
