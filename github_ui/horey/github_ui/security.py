"""
Request checks: Host header (DNS rebinding), control token, body size and type.
Applied as a pure ASGI middleware. No CORS headers are ever sent.
"""

import hmac
import json

EXEMPT_PATHS = ("/health-check",)
MUTATING_METHODS = ("POST", "PATCH", "PUT", "DELETE")
BODY_METHODS = ("POST", "PATCH", "PUT")
TOKEN_HEADER = "x-github-ui-token"
MAX_BODY_BYTES = 256 * 1024


class RequestError(Exception):
    """
    Request rejected: HTTP status, error code and human text.
    """

    def __init__(self, status_code: int, error: str, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.error = error
        self.detail = detail


def host_name(host_header: str | None) -> str | None:
    """
    Host header -> host name without port, lower case. "[::1]:8080" -> "::1".

    :param host_header:
    :return:
    """

    if not host_header:
        return None
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else None
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_allowed(host_header: str | None, allowed_hosts: list[str]) -> bool:
    """
    Is the Host header name in allowed_hosts.

    :param host_header:
    :param allowed_hosts:
    :return:
    """

    name = host_name(host_header)
    return name is not None and name in [host.strip("[]").lower() for host in allowed_hosts]


def token_valid(provided: str | None, expected: str | None) -> bool:
    """
    Constant time token comparison.

    :param provided:
    :param expected:
    :return:
    """

    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def check_request(method: str, path: str, headers: dict, allowed_hosts: list[str], control_token: str):
    """
    Raise RequestError when the request must be rejected. headers: lower case names.

    :param method:
    :param path:
    :param headers:
    :param allowed_hosts:
    :param control_token:
    :return:
    """

    if path in EXEMPT_PATHS:
        return
    if not host_allowed(headers.get("host"), allowed_hosts):
        raise RequestError(403, "forbidden_host", "Host header is not allowed")
    if method in MUTATING_METHODS and not token_valid(headers.get(TOKEN_HEADER), control_token):
        raise RequestError(401, "unauthorized", "Missing or invalid X-GitHub-UI-Token header")
    if method in BODY_METHODS:
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError as error:
                raise RequestError(400, "invalid_input", "Invalid Content-Length") from error
            if length > MAX_BODY_BYTES:
                raise RequestError(413, "payload_too_large", f"Request body exceeds {MAX_BODY_BYTES} bytes")
        has_body = (content_length not in (None, "0")) or "transfer-encoding" in headers
        content_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if has_body and content_type != "application/json":
            raise RequestError(415, "unsupported_media_type", "Content-Type must be application/json")


def error_body(error: str, detail: str) -> bytes:
    """
    JSON error body.

    :param error:
    :param detail:
    :return:
    """

    return json.dumps({"error": error, "detail": detail}).encode("utf-8")


class SecurityMiddleware:
    """
    ASGI middleware applying check_request and limiting the body size while it is received.
    """

    def __init__(self, app, configuration):
        self.app = app
        self.configuration = configuration

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {}
        for key, value in scope.get("headers") or []:
            headers[key.decode("latin-1").lower()] = value.decode("latin-1")
        try:
            check_request(scope["method"].upper(), scope["path"], headers, self.configuration.allowed_hosts,
                          self.configuration.control_token)
        except RequestError as error:
            await self._send_error(send, error)
            return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_BODY_BYTES:
                    raise RequestError(413, "payload_too_large", f"Request body exceeds {MAX_BODY_BYTES} bytes")
            return message

        response_started = False

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except RequestError as error:
            if response_started:
                raise
            await self._send_error(send, error)

    @staticmethod
    async def _send_error(send, error: RequestError):
        body = error_body(error.error, error.detail)
        await send({"type": "http.response.start", "status": error.status_code,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
