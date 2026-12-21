"""
MCP tools of horey.infrastructure_api HTTPProbeAPI: a read-only HTTP(S) probe of public URLs (no AWS call).
"""

from typing import Any

from horey.infrastructure_api.http_probe_api import HTTPProbeAPI
from horey.infrastructure_api.mcp_tools.base_mcp_tools import BaseMCPTools


class HTTPProbeAPIMCPTools(BaseMCPTools):
    """
    HTTPProbeAPI tools.
    """

    def http_probe_api(self, configuration_name: str | None) -> HTTPProbeAPI:
        """
        HTTPProbeAPI limited to the configuration's http_probe_allowed_hosts (empty - any public host).
        """

        return HTTPProbeAPI(allowed_hosts=self.environment_api(configuration_name).configuration.http_probe_allowed_hosts)

    def register(self) -> None:
        """
        Register the tools.

        :return:
        """

        # pylint: disable= too-many-arguments, too-many-positional-arguments
        @self.registry.tool(read_only=True)
        def http_probe(url: str, method: str = "GET", origin: str = "", request_headers: dict[str, str] | None = None,
                       follow_redirects: bool = False, configuration_name: str | None = None) -> dict[str, Any]:
            """
            Send one HTTP(S) request to a public URL and report what a client sees, without the body: status, all
            response headers (values cut to 2 KiB, Set-Cookie values redacted), TLS (version, cipher, SNI, verified,
            certificate subject / SANs / issuer / validity - also when verification fails), DNS answers (A, AAAA,
            canonical name / CNAME target, the address used), timings (dns, connect, tls, first byte, total ms).
            Failures (DNS, connection, TLS handshake or certificate, HTTP) are returned in "error", not raised.
            Use it to confirm a CORS / CSP / X-Frame-Options / HSTS / caching (Age, X-Cache, Via) / TLS problem before
            and after a fix, e.g. on a CloudFront site.
            method: GET, HEAD or OPTIONS only. origin: sends Origin (e.g. "https://app.horey.com") and returns
            cors_verdict (allow_origin, origin_allowed, allow_credentials, allow_methods, allow_headers, vary_has_origin,
            problems); with OPTIONS it is a CORS preflight (Access-Control-Request-Method GET unless given in
            request_headers, e.g. {"Access-Control-Request-Method": "PUT", "Access-Control-Request-Headers":
            "authorization"}). request_headers: extra headers, not Host / Content-Length / Connection.
            follow_redirects: up to 5, listed in redirects.
            The request comes from the MCP server's egress IP (not the user's network) over HTTP/1.1, 5 s timeout.
            Only public addresses: private, loopback, link-local, metadata and shared ranges are refused, redirects
            included; a configuration may restrict the hosts further (http_probe_allowed_hosts).
            """
            return self.http_probe_api(configuration_name).probe(
                url, method=method, origin=origin, request_headers=request_headers, follow_redirects=follow_redirects)
