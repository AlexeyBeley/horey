"""
HTTP probe: method whitelist, SSRF guard (private / metadata addresses, redirects), allow-list, failures returned as
results, TLS details and CORS verdict. No network: IP literals, a stubbed resolver and local HTTP(S) servers on
127.0.0.1 with a self-signed certificate.
"""

import datetime
import http.server
import ipaddress
import json
import socket
import ssl
import threading
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from inspection_stubs import (StubbedAWS, call, call_error, fixture_aws,  # pylint: disable= unused-import
                              fixture_mcp_server)
from mcp.server.mcpserver import MCPServer

from horey.infrastructure_api.http_probe_api import HTTPProbeAPI
from horey.infrastructure_api.mcp_tools import register_mcp_tools
from horey.mcp.mcp_tools_registry import MCPToolsRegistry

# pylint: disable= missing-function-docstring
# pylint infers the probe result values from its initial dict literal (None): "tls", "dns" and "error" are
# set later.
# pylint: disable= unsupported-membership-test, unsubscriptable-object


@pytest.fixture(name="tls_files", scope="module")
def fixture_tls_files(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """
    Self-signed certificate for localhost / 127.0.0.1: (certificate path, key path).
    """

    directory = tmp_path_factory.mktemp("tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "org-horey")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=30))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                               x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                  critical=False)
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                   .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                                key_encipherment=False, data_encipherment=False, key_agreement=False,
                                                key_cert_sign=True, crl_sign=True, encipher_only=False,
                                                decipher_only=False), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
                   .sign(key, hashes.SHA256()))
    certificate_path = directory / "certificate.pem"
    key_path = directory / "key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(certificate_path), str(key_path)


class ProbeServer:
    """
    HTTP(S) server on 127.0.0.1: answers each path with (status, headers), records the requests.
    """

    def __init__(self, tls_files: tuple[str, str] | None = None) -> None:
        self.responses: dict[str, tuple[int, list[tuple[str, str]]]] = {}
        self.requests: list[dict[str, Any]] = []
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):  # pylint: disable= missing-class-docstring
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                server.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers)})
                status, headers = server.responses.get(self.path, (404, []))
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                body = b"body-horey" if self.command == "GET" else b""
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_HEAD = do_OPTIONS = answer

            def log_message(self, *args: Any) -> None:  # pylint: disable= arguments-differ
                return

        class QuietServer(http.server.ThreadingHTTPServer):  # pylint: disable= missing-class-docstring
            def handle_error(self, request: Any, client_address: Any) -> None:
                return  # the TLS tests break handshakes on purpose

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        if tls_files:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls_files)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.scheme = "https" if tls_files else "http"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str, host: str = "localhost") -> str:
        return f"{self.scheme}://{host}:{self.server.server_address[1]}{path}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(name="allow_loopback")
def fixture_allow_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The SSRF guard lets loopback addresses through (the local test servers), everything else as usual.
    """

    original = HTTPProbeAPI.is_public_address
    monkeypatch.setattr(HTTPProbeAPI, "is_public_address",
                        lambda self, address: address.is_loopback or original(self, address))


@pytest.fixture(name="http_server")
def fixture_http_server(allow_loopback: None) -> Any:  # pylint: disable= unused-argument
    server = ProbeServer()
    yield server
    server.stop()


@pytest.fixture(name="https_server")
def fixture_https_server(allow_loopback: None, tls_files: tuple[str, str]) -> Any:  # pylint: disable= unused-argument
    server = ProbeServer(tls_files)
    yield server
    server.stop()


def fake_resolver(monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[str]]) -> None:
    """
    socket.getaddrinfo answering only the given host names.
    """

    def getaddrinfo(host: str, port: int, *_args: Any, **_kwargs: Any) -> list[Any]:
        if host not in answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6,
                 "edge-horey.cloudfront.net" if index == 0 else "", (address, port)) for index, address in
                enumerate(answers[host])]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


# ---- refused before any request ----

@pytest.mark.unit
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "TRACE", "CONNECT"])
def test_method_whitelist(aws: StubbedAWS, mcp_server: MCPServer, method: str) -> None:  # pylint: disable= unused-argument
    text = call_error(mcp_server, "http_probe", {"url": "https://horey.com/", "method": method})
    assert "Only GET, HEAD, OPTIONS requests are sent" in text


@pytest.mark.unit
@pytest.mark.parametrize("url, message", [
    ("ftp://horey.com/", "Only http and https"), ("file:///etc/passwd", "Only http and https"),
    ("gopher://horey.com/", "Only http and https"), ("https://user-horey:pass-horey@horey.com/", "Credentials"),
    ("https:///path", "No host"), ("https://horey.com:99999/", "Invalid port"),
    ("https://horey.com/\r\nX-Injected: 1", "Invalid URL")])
def test_url_checks(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        HTTPProbeAPI().probe(url)


@pytest.mark.unit
@pytest.mark.parametrize("url", [
    "http://10.0.0.1/", "http://172.16.5.4/", "http://192.168.1.1/", "http://127.0.0.1:8080/", "http://0.0.0.0/",
    "http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/", "http://[::1]/", "http://[fd00:ec2::254]/",
    "http://[fe80::1]/", "http://[::ffff:10.0.0.1]/", "http://224.0.0.1/", "http://localhost/"])
def test_ssrf_guard_refuses_non_public_addresses(url: str) -> None:
    with pytest.raises(ValueError, match="is not a public address"):
        HTTPProbeAPI().probe(url)


@pytest.mark.unit
def test_ssrf_guard_through_the_tool(aws: StubbedAWS, mcp_server: MCPServer) -> None:  # pylint: disable= unused-argument
    text = call_error(mcp_server, "http_probe", {"url": "http://169.254.169.254/latest/meta-data/iam/"})
    assert "169.254.169.254 is not a public address" in text


@pytest.mark.unit
def test_ssrf_guard_host_resolving_to_a_private_address(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_resolver(monkeypatch, {"internal.horey.com": ["93.184.215.14", "10.1.2.3"]})
    with pytest.raises(ValueError, match="10.1.2.3 is not a public address"):
        HTTPProbeAPI().probe("https://internal.horey.com/")


@pytest.mark.unit
def test_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="not in the allowed hosts"):
        HTTPProbeAPI(allowed_hosts=["*.horey.com"]).probe("https://other-horey.net/")
    with pytest.raises(ValueError, match="not in the allowed hosts"):
        HTTPProbeAPI(allowed_hosts=["*.horey.com"]).probe("https://horey.com/")
    fake_resolver(monkeypatch, {"app.horey.com": ["10.0.0.7"]})
    with pytest.raises(ValueError, match="is not a public address"):
        HTTPProbeAPI(allowed_hosts=["*.horey.com"]).probe("https://APP.horey.com/")


@pytest.mark.unit
def test_allow_list_from_the_configuration(aws: StubbedAWS, tmp_path: Path) -> None:  # pylint: disable= unused-argument
    configurations_dir_path = tmp_path / "configurations"
    configurations_dir_path.mkdir()
    (configurations_dir_path / "infrastructure_api_configuration_dev_horey.json").write_text(json.dumps(
        {"region": "us-east-1", "data_directory_path": str(tmp_path / "data"),
         "http_probe_allowed_hosts": ["*.horey.com"]}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "infrastructure_api", configurations_dir_path))
    text = call_error(mcp_server, "http_probe", {"url": "https://other-horey.net/"})
    assert "other-horey.net is not in the allowed hosts of the configuration: *.horey.com" in text


@pytest.mark.unit
@pytest.mark.parametrize("request_headers, message", [
    ({"Host": "other-horey.net"}, "cannot be set"), ({"Content-Length": "10"}, "cannot be set"),
    ({"X-Test": "a\r\nX-Injected: 1"}, "Invalid request header"), ({"Bad Name": "a"}, "Invalid request header"),
    ({f"X-Header-{index}": "a" for index in range(21)}, "At most 20")])
def test_request_header_checks(request_headers: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        HTTPProbeAPI().probe("https://horey.com/", request_headers=request_headers)


# ---- failures are results ----

@pytest.mark.unit
def test_dns_failure_is_a_result(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_resolver(monkeypatch, {})
    result = HTTPProbeAPI().probe("https://missing.horey.com/")
    assert result["status"] is None and "DNS resolution of missing.horey.com failed" in result["error"]
    assert "total" in result["timings_ms"]


@pytest.mark.unit
def test_tls_verification_failure_is_a_result(https_server: ProbeServer) -> None:
    result = HTTPProbeAPI().probe(https_server.url("/"))
    assert result["status"] is None and "TLS certificate verification failed" in result["error"]
    tls = result["tls"]
    assert tls["verified"] is False and tls["sni"] == "localhost" and tls["verify_code"]
    assert "self-signed" in tls["error"] or "self signed" in tls["error"]
    assert "CN=localhost" in tls["certificate"]["subject"]
    assert tls["certificate"]["subject_alternative_names"] == ["localhost", "127.0.0.1"]
    assert 28 <= tls["certificate"]["days_to_expiry"] <= 30
    assert not https_server.requests


@pytest.mark.unit
def test_tls_handshake_failure_is_a_result(http_server: ProbeServer) -> None:
    result = HTTPProbeAPI().probe(http_server.url("/").replace("http://", "https://"))
    assert result["status"] is None and "TLS handshake failed" in result["error"] and result["tls"]["error"]


@pytest.mark.unit
def test_connection_failure_is_a_result(allow_loopback: None) -> None:  # pylint: disable= unused-argument
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    result = HTTPProbeAPI().probe(f"http://127.0.0.1:{port}/")
    assert result["status"] is None and "TCP connection to 127.0.0.1" in result["error"]


# ---- responses ----

@pytest.mark.unit
def test_cors_preflight_verdict_over_https(https_server: ProbeServer, tls_files: tuple[str, str]) -> None:
    origin = "https://app.horey.com"
    https_server.responses["/api/items?id=1"] = (204, [
        ("Access-Control-Allow-Origin", origin), ("Access-Control-Allow-Methods", "GET, PUT"),
        ("Access-Control-Allow-Headers", "authorization"), ("Access-Control-Max-Age", "600"), ("Vary", "Origin"),
        ("Set-Cookie", "session=cookie-horey-value; Path=/; Secure"), ("Set-Cookie", "tracking=t-horey"),
        ("X-Frame-Options", "DENY"), ("Content-Security-Policy", "default-src 'self'" + " a" * 2000)])
    result = HTTPProbeAPI(cafile=tls_files[0]).probe(https_server.url("/api/items?id=1"), method="options",
                                                     origin=origin,
                                                     request_headers={"Access-Control-Request-Headers": "authorization"})
    assert result["status"] == 204 and result["error"] is None and result["http_version"] == "HTTP/1.1"
    request = https_server.requests[-1]
    assert request["method"] == "OPTIONS" and request["path"] == "/api/items?id=1"
    assert request["headers"]["Origin"] == origin and request["headers"]["Access-Control-Request-Method"] == "GET"
    assert request["headers"]["Access-Control-Request-Headers"] == "authorization"
    assert request["headers"]["Host"] == f"localhost:{https_server.server.server_address[1]}"
    verdict = result["cors_verdict"]
    assert verdict == {"origin": origin, "allow_origin": origin, "origin_allowed": True, "allow_credentials": False,
                       "allow_methods": "GET, PUT", "allow_headers": "authorization", "expose_headers": None,
                       "max_age": "600", "vary_has_origin": True, "problems": []}
    headers = result["headers"]
    assert headers["set-cookie"] == ["session=***redacted***; Path=/; Secure", "tracking=***redacted***"]
    assert headers["x-frame-options"] == "DENY" and headers["content-security-policy"].endswith("...(truncated)")
    assert len(headers["content-security-policy"]) == 2048 + len("...(truncated)")
    tls = result["tls"]
    assert tls["verified"] is True and tls["version"].startswith("TLSv1.") and tls["cipher"]
    assert tls["certificate"]["issuer"] == tls["certificate"]["subject"]
    assert result["dns"]["connected_address"] == "127.0.0.1" and "127.0.0.1" in result["dns"]["a"]
    assert set(result["timings_ms"]) == {"dns", "connect", "tls", "first_byte", "total"}
    dumped = json.dumps(result)
    assert "cookie-horey-value" not in dumped and "t-horey" not in dumped and "body-horey" not in dumped


@pytest.mark.unit
def test_get_without_origin_has_no_verdict(http_server: ProbeServer) -> None:
    http_server.responses["/"] = (200, [("Cache-Control", "max-age=60")])
    result = HTTPProbeAPI().probe(http_server.url("/", host="127.0.0.1"), method="HEAD")
    assert result["status"] == 200 and "cors_verdict" not in result and result["tls"] is None
    assert http_server.requests[-1]["method"] == "HEAD" and "Origin" not in http_server.requests[-1]["headers"]


@pytest.mark.unit
def test_redirect_to_a_private_address_is_refused(http_server: ProbeServer) -> None:
    http_server.responses["/login"] = (302, [("Location", "http://169.254.169.254/latest/meta-data/")])
    result = HTTPProbeAPI().probe(http_server.url("/login"))
    assert result["status"] == 302 and result["redirects"] == []
    assert result["headers"]["location"] == "http://169.254.169.254/latest/meta-data/"
    with pytest.raises(ValueError, match="169.254.169.254 is not a public address"):
        HTTPProbeAPI().probe(http_server.url("/login"), follow_redirects=True)


@pytest.mark.unit
def test_redirects_followed(http_server: ProbeServer) -> None:
    http_server.responses["/a"] = (301, [("Location", "/b")])
    http_server.responses["/b"] = (303, [("Location", http_server.url("/c"))])
    http_server.responses["/c"] = (200, [])
    result = HTTPProbeAPI().probe(http_server.url("/a"), method="GET", follow_redirects=True)
    assert result["status"] == 200 and result["url"] == http_server.url("/c")
    assert [(item["status"], item["location"]) for item in result["redirects"]] == [(301, "/b"),
                                                                                    (303, http_server.url("/c"))]
    http_server.responses["/loop"] = (302, [("Location", "/loop")])
    result = HTTPProbeAPI().probe(http_server.url("/loop"), follow_redirects=True)
    assert result["error"] == "More than 5 redirects" and len(result["redirects"]) == 5


# ---- formatting ----

@pytest.mark.unit
@pytest.mark.parametrize("headers, problem", [
    ({"access-control-allow-origin": "*", "access-control-allow-credentials": "true"}, "with credentials"),
    ({"access-control-allow-origin": ["https://app.horey.com", "*"]}, "several Access-Control-Allow-Origin"),
    ({"access-control-allow-origin": "https://app.horey.com"}, "Vary has no Origin")])
def test_cors_verdict_problems(headers: dict[str, Any], problem: str) -> None:
    verdict = HTTPProbeAPI.cors_verdict(headers, "https://app.horey.com")
    assert any(problem in item for item in verdict["problems"])


@pytest.mark.unit
def test_cors_verdict_origin_not_allowed() -> None:
    verdict = HTTPProbeAPI.cors_verdict({"access-control-allow-origin": "https://horey.com", "vary": "Accept, Origin"},
                                        "https://app.horey.com")
    assert verdict["origin_allowed"] is False and verdict["vary_has_origin"] is True
    assert HTTPProbeAPI.cors_verdict({}, "https://app.horey.com")["origin_allowed"] is False


@pytest.mark.unit
def test_public_addresses_allowed() -> None:
    api = HTTPProbeAPI()
    for address in ["93.184.215.14", "8.8.8.8", "2606:4700:4700::1111"]:
        assert api.is_public_address(ipaddress.ip_address(address)), address
