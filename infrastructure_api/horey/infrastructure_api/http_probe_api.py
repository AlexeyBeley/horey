"""
HTTP(S) probe of a public URL from the MCP server: status, response headers, TLS certificate, DNS answers, timings and
a CORS verdict. Not an AWS call (no IAM action): the request leaves from the MCP server's network, i.e. its egress
IP, not the user's.

Read-only: only GET, HEAD and OPTIONS, no request body, the response body is never read. SSRF guard: only http/https,
the host is resolved first and refused unless every address is public (no private, loopback, link-local, shared,
metadata or multicast ranges); the connection goes to the checked address, so DNS cannot change it in between.
Every redirect is checked the same way. An optional allow-list of host patterns narrows the reachable hosts.
"""

import datetime
import fnmatch
import http.client
import ipaddress
import re
import socket
import ssl
import time
import urllib.parse
from typing import Any

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class HTTPProbeAPI:
    """
    One probe per call; nothing kept between calls.
    """

    METHODS = ("GET", "HEAD", "OPTIONS")
    SCHEMES = ("http", "https")
    TIMEOUT_SECONDS = 5.0
    MAX_REDIRECTS = 5
    MAX_HEADER_VALUE_CHARS = 2048
    MAX_REQUEST_HEADERS = 20
    REDACTED = "***redacted***"
    USER_AGENT = "horey-http-probe"
    REDIRECT_STATUSES = (301, 302, 303, 307, 308)
    # Refused on top of every address that is not globally routable (ipaddress is_global).
    BLOCKED_NETWORKS = [ipaddress.ip_network(network) for network in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
        "192.168.0.0/16", "::1/128", "fc00::/7", "fe80::/10")]
    FORBIDDEN_REQUEST_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "upgrade", "te",
                                 "expect", "proxy-authorization"}
    HEADER_NAME_PATTERN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")

    def __init__(self, allowed_hosts: list[str] | None = None, cafile: str | None = None) -> None:
        """

        :param allowed_hosts: host patterns ("*.horey.com", "horey.com"); empty - any public host
        :param cafile: CA bundle to verify TLS certificates with, None - the system trust store
        """

        self.allowed_hosts = [pattern.lower() for pattern in allowed_hosts or []]
        self.cafile = cafile

    def is_public_address(self, address: IPAddress) -> bool:
        """
        The address may be probed: globally routable and in none of the BLOCKED_NETWORKS.
        """

        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return address.is_global and not address.is_multicast and \
            not any(address in network for network in self.BLOCKED_NETWORKS if network.version == address.version)

    def check_url(self, url: str) -> urllib.parse.SplitResult:
        """
        Scheme, host and allow-list checks.

        :raises ValueError:
        """

        if any(character in url for character in "\r\n\t "):
            raise ValueError(f"Invalid URL {url!r}")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme.lower() not in self.SCHEMES:
            raise ValueError(f"Only http and https URLs can be probed, not {parsed.scheme!r}")
        if not parsed.hostname:
            raise ValueError(f"No host in {url!r}")
        if parsed.username or parsed.password:
            raise ValueError("Credentials in the URL are not accepted")
        try:
            _ = parsed.port
        except ValueError as error_inst:
            raise ValueError(f"Invalid port in {url!r}: {error_inst}") from None
        host = parsed.hostname.lower().rstrip(".")
        if self.allowed_hosts and not any(fnmatch.fnmatchcase(host, pattern) for pattern in self.allowed_hosts):
            raise ValueError(f"{host} is not in the allowed hosts of the configuration: "
                             f"{', '.join(self.allowed_hosts)}")
        return parsed

    def resolve(self, host: str, port: int) -> dict[str, Any]:
        """
        DNS answers of the host (the system resolver of the MCP server).

        :return: {"host", "canonical_name", "a", "aaaa", "addresses"}; "error" when resolution failed
        """

        ret: dict[str, Any] = {"host": host, "canonical_name": None, "a": [], "aaaa": [], "addresses": []}
        try:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_CANONNAME)
        except (socket.gaierror, UnicodeError) as error_inst:
            ret["error"] = f"DNS resolution of {host} failed: {error_inst}"
            return ret
        for family, _, _, canonical_name, sockaddr in answers:
            if canonical_name and canonical_name.rstrip(".").lower() != host and not ret["canonical_name"]:
                ret["canonical_name"] = canonical_name.rstrip(".").lower()
            address = sockaddr[0].split("%", 1)[0]
            if address not in ret["addresses"]:
                ret["addresses"].append(address)
                ret["a" if family == socket.AF_INET else "aaaa"].append(address)
        return ret

    def guard(self, url: str, addresses: list[str]) -> None:
        """
        Refuse unless every resolved address is public.

        :raises ValueError:
        """

        for address in addresses:
            if not self.is_public_address(ipaddress.ip_address(address)):
                raise ValueError(f"{url} refused: {address} is not a public address")

    @staticmethod
    def certificate_details(der: bytes | None) -> dict[str, Any] | None:
        """
        Subject, SANs, issuer and validity of a DER certificate.
        """

        if not der:
            return None
        try:
            # pylint: disable= import-outside-toplevel
            from cryptography import x509
        except ImportError:
            return {"error": "the cryptography package is not installed: certificate details unavailable"}
        certificate = x509.load_der_x509_certificate(der)
        try:
            san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            names = san.get_values_for_type(x509.DNSName) + [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
        except x509.ExtensionNotFound:
            names = []
        not_after = certificate.not_valid_after_utc
        return {"subject": certificate.subject.rfc4514_string(), "subject_alternative_names": names,
                "issuer": certificate.issuer.rfc4514_string(),
                "not_before": certificate.not_valid_before_utc.isoformat().replace("+00:00", "Z"),
                "not_after": not_after.isoformat().replace("+00:00", "Z"),
                "days_to_expiry": (not_after - datetime.datetime.now(datetime.timezone.utc)).days}

    def connect(self, addresses: list[str], port: int, timeout: float) -> tuple[socket.socket, str]:
        """
        TCP connection to the first reachable address.

        :raises OSError: none reachable
        """

        error: OSError | None = None
        for address in addresses:
            try:
                return socket.create_connection((address, port), timeout=timeout), address
            except OSError as error_inst:
                error = error_inst
        raise error or OSError("no address")

    def tls_handshake(self, sock: socket.socket, host: str, verify: bool) -> ssl.SSLSocket:
        """
        TLS over a connected socket, SNI host.
        """

        context = ssl.create_default_context(cafile=self.cafile)
        if not verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        return context.wrap_socket(sock, server_hostname=host)

    def unverified_certificate(self, address: str, port: int, host: str, timeout: float) -> dict[str, Any] | None:
        """
        The certificate the server presents, without verifying it (after a verification failure), best effort.
        """

        try:
            with self.tls_handshake(socket.create_connection((address, port), timeout=timeout), host,
                                    verify=False) as tls_socket:
                return self.certificate_details(tls_socket.getpeercert(binary_form=True))
        except (OSError, ValueError):
            return None

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def secure(self, sock: socket.socket, host: str, address: str, port: int,
               timeout: float) -> tuple[ssl.SSLSocket | None, dict[str, Any], str | None]:
        """
        TLS handshake verifying the certificate. After a verification failure the presented certificate is read
        again, unverified, to report it.

        :return: TLS socket (None on failure), {"sni", "verified", "version", "cipher", "error", "certificate"},
            error
        """

        tls: dict[str, Any] = {"sni": host, "verified": False, "version": None, "cipher": None, "error": None,
                               "certificate": None}
        try:
            sock.settimeout(timeout)
            tls_socket = self.tls_handshake(sock, host, verify=True)
        except ssl.SSLCertVerificationError as error_inst:
            message = str(error_inst.verify_message or error_inst)
            tls.update({"error": message, "verify_code": error_inst.verify_code,
                        "certificate": self.unverified_certificate(address, port, host, timeout)})
            return None, tls, f"TLS certificate verification failed: {message}"
        except (ssl.SSLError, OSError) as error_inst:
            tls["error"] = str(error_inst)
            return None, tls, f"TLS handshake failed: {error_inst}"
        cipher = tls_socket.cipher()
        tls.update({"verified": True, "version": tls_socket.version(), "cipher": cipher[0] if cipher else None,
                    "certificate": self.certificate_details(tls_socket.getpeercert(binary_form=True))})
        return tls_socket, tls, None

    @classmethod
    def format_headers(cls, headers: list[tuple[str, str]]) -> dict[str, Any]:
        """
        Response headers by lowercase name (a list when repeated), values capped, Set-Cookie values redacted.
        """

        ret: dict[str, Any] = {}
        for name, value in headers:
            name = name.lower()
            if name == "set-cookie":
                cookie, _, attributes = value.partition(";")
                value = f"{cookie.split('=', 1)[0].strip()}={cls.REDACTED}" + (f";{attributes}" if attributes else "")
            if len(value) > cls.MAX_HEADER_VALUE_CHARS:
                value = value[:cls.MAX_HEADER_VALUE_CHARS] + "...(truncated)"
            if name in ret:
                ret[name] = (ret[name] if isinstance(ret[name], list) else [ret[name]]) + [value]
            else:
                ret[name] = value
        return ret

    @staticmethod
    def cors_verdict(headers: dict[str, Any], origin: str) -> dict[str, Any]:
        """
        What the CORS response headers mean for the origin.
        """

        def value(name: str) -> str | None:
            header = headers.get(name)
            return ", ".join(header) if isinstance(header, list) else header

        allow_origin = headers.get("access-control-allow-origin")
        allow_credentials = (value("access-control-allow-credentials") or "").strip().lower() == "true"
        vary = [item.strip().lower() for item in (value("vary") or "").split(",")]
        problems = []
        if isinstance(allow_origin, list):
            problems.append("several Access-Control-Allow-Origin headers: browsers reject the response")
        if allow_origin == "*" and allow_credentials:
            problems.append("Access-Control-Allow-Origin * with credentials: browsers reject credentialed requests")
        if allow_origin not in (None, "*") and "origin" not in vary and "*" not in vary:
            problems.append("Access-Control-Allow-Origin depends on the origin but Vary has no Origin: a cache may "
                            "serve one origin's response to another")
        return {"origin": origin, "allow_origin": value("access-control-allow-origin"),
                "origin_allowed": allow_origin in ("*", origin), "allow_credentials": allow_credentials,
                "allow_methods": value("access-control-allow-methods"),
                "allow_headers": value("access-control-allow-headers"),
                "expose_headers": value("access-control-expose-headers"), "max_age": value("access-control-max-age"),
                "vary_has_origin": "origin" in vary or "*" in vary, "problems": problems}

    def request_headers(self, host_header: str, method: str, origin: str,
                        request_headers: dict[str, str] | None) -> list[tuple[str, str]]:
        """
        The request headers: Host, User-Agent, Accept, the caller's headers, Origin and the preflight
        Access-Control-Request-Method (default GET) for OPTIONS with an origin.

        :raises ValueError: invalid or forbidden headers
        """

        request_headers = dict(request_headers or {})
        if len(request_headers) > self.MAX_REQUEST_HEADERS:
            raise ValueError(f"At most {self.MAX_REQUEST_HEADERS} request headers")
        for name, header_value in [*request_headers.items(), ("Origin", origin)]:
            if not self.HEADER_NAME_PATTERN.fullmatch(name) or any(character in str(header_value)
                                                                    for character in "\r\n\0"):
                raise ValueError(f"Invalid request header {name!r}")
            if name.lower() in self.FORBIDDEN_REQUEST_HEADERS:
                raise ValueError(f"The request header {name} cannot be set")
        headers = [("Host", host_header), ("User-Agent", self.USER_AGENT), ("Accept", "*/*")]
        lower_names = {name.lower() for name in request_headers}
        headers = [header for header in headers if header[0].lower() not in lower_names or header[0] == "Host"]
        headers += [(name, str(header_value)) for name, header_value in request_headers.items()]
        if origin:
            headers = [header for header in headers if header[0].lower() != "origin"] + [("Origin", origin)]
            if method == "OPTIONS" and "access-control-request-method" not in lower_names:
                headers.append(("Access-Control-Request-Method", "GET"))
        return headers

    # pylint: disable= too-many-locals
    def probe_once(self, url: str, method: str, origin: str,
                   request_headers: dict[str, str] | None) -> dict[str, Any]:
        """
        One request, no redirect followed.

        :raises ValueError: refused by the URL checks or the SSRF guard
        """

        parsed = self.check_url(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname.lower().rstrip(".")
        default_port = 443 if scheme == "https" else 80
        port = parsed.port or default_port
        host_header = (f"[{host}]" if ":" in host else host) + (f":{port}" if port != default_port else "")
        headers = self.request_headers(host_header, method, origin, request_headers)
        start = time.monotonic()
        deadline = start + self.TIMEOUT_SECONDS
        timings: dict[str, float] = {}
        result: dict[str, Any] = {"url": url, "method": method, "status": None, "reason": None, "http_version": None,
                                  "headers": {}, "tls": None, "dns": None, "timings_ms": timings, "error": None}

        def elapsed(name: str, since: float) -> float:
            now = time.monotonic()
            timings[name] = round((now - since) * 1000, 1)
            return now

        def remaining() -> float:
            return max(0.1, deadline - time.monotonic())

        dns = self.resolve(host, port)
        result["dns"] = dns
        phase_start = elapsed("dns", start)
        if dns.get("error"):
            result["error"] = dns["error"]
            elapsed("total", start)
            return result
        self.guard(url, dns["addresses"])

        try:
            sock, dns["connected_address"] = self.connect(dns["addresses"], port, remaining())
        except OSError as error_inst:
            result["error"] = f"TCP connection to {host}:{port} failed: {error_inst}"
            elapsed("total", start)
            return result
        phase_start = elapsed("connect", phase_start)

        try:
            if scheme == "https":
                tls_socket, result["tls"], result["error"] = self.secure(sock, host, dns["connected_address"], port,
                                                                         remaining())
                if tls_socket is None:
                    return result
                sock = tls_socket
                phase_start = elapsed("tls", phase_start)

            sock.settimeout(remaining())
            connection = http.client.HTTPConnection(host, port, timeout=remaining())
            connection.sock = sock
            connection.putrequest(method, urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, "")),
                                  skip_host=True, skip_accept_encoding=True)
            for name, header_value in headers:
                connection.putheader(name, header_value)
            connection.endheaders()
            response = connection.getresponse()
            elapsed("first_byte", phase_start)
            result.update({"status": response.status, "reason": response.reason,
                           "http_version": "HTTP/1.1" if response.version == 11 else "HTTP/1.0",
                           "headers": self.format_headers(response.getheaders())})
            if origin:
                result["cors_verdict"] = self.cors_verdict(result["headers"], origin)
        except (OSError, http.client.HTTPException) as error_inst:
            result["error"] = f"HTTP request failed: {type(error_inst).__name__}: {error_inst}"
        finally:
            sock.close()
            elapsed("total", start)
        return result

    # pylint: disable= too-many-arguments, too-many-positional-arguments
    def probe(self, url: str, method: str = "GET", origin: str = "", request_headers: dict[str, str] | None = None,
              follow_redirects: bool = False) -> dict[str, Any]:
        """
        Probe a URL; DNS, connection, TLS and HTTP failures are part of the result ("error"), not exceptions.

        :param url: http(s)://host[:port]/path?query
        :param method: GET, HEAD or OPTIONS
        :param origin: Origin header to send (CORS test), e.g. "https://app.horey.com"; with OPTIONS it is a
            preflight (Access-Control-Request-Method GET unless given in request_headers)
        :param request_headers: extra request headers (not Host, Content-Length, Connection...)
        :param follow_redirects: follow up to MAX_REDIRECTS redirects, each checked by the SSRF guard
        :return: see probe_once, with "redirects" ([{"url", "status", "location"}]) followed before the result
        :raises ValueError: invalid method/URL/headers, a host outside the allow-list, a non-public address
        """

        method = (method or "GET").upper()
        if method not in self.METHODS:
            raise ValueError(f"Only {', '.join(self.METHODS)} requests are sent, not {method}")
        redirects = []
        while True:
            result = self.probe_once(url, method, origin, request_headers)
            location = result["headers"].get("location")
            if not follow_redirects or result["status"] not in self.REDIRECT_STATUSES or \
                    not isinstance(location, str):
                break
            if len(redirects) == self.MAX_REDIRECTS:
                result["error"] = f"More than {self.MAX_REDIRECTS} redirects"
                break
            redirects.append({"url": url, "status": result["status"], "location": location})
            url = urllib.parse.urljoin(url, location)
            if result["status"] == 303 and method != "HEAD":
                method = "GET"
        result["redirects"] = redirects
        return result
