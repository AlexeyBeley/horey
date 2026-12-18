"""
FastAPI HTTP server. Every request is answered from the monitor's in-memory snapshot.

python -m horey.github_ui.server
"""

import json
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from horey.github_ui import renderer
from horey.github_ui.github_ui_configuration_policy import GithubUIConfigurationPolicy
from horey.github_ui.monitor import GithubUIMonitor, TooManyItemsError
from horey.github_ui.monitored_item import UNCHANGED, InvalidItemError, MonitoredItem, format_utc, parse_since
from horey.github_ui.security import MAX_BODY_BYTES, RequestError, SecurityMiddleware
from horey.h_logger import get_logger

logger = get_logger()

PAGE_FILE_PATH = Path(__file__).parent / "html" / "page.html"
POLL_PLACEHOLDER = "__PAGE_POLL_SECONDS__"
HTTP_ERROR_CODES = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large",
                    415: "unsupported_media_type", 422: "invalid_input"}


def error_response(status_code: int, error: str, detail: str) -> JSONResponse:
    """
    JSON error {"error", "detail"}.

    :param status_code:
    :param error:
    :param detail:
    :return:
    """

    return JSONResponse(status_code=status_code, content={"error": error, "detail": detail})


async def read_json(request: Request):
    """
    Request body as JSON (size limited). Raises RequestError.

    :param request:
    :return:
    """

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise RequestError(413, "payload_too_large", f"Request body exceeds {MAX_BODY_BYTES} bytes")
    if not body:
        raise RequestError(422, "invalid_input", "JSON body is required")
    try:
        return json.loads(body)
    except ValueError as error:
        raise RequestError(422, "invalid_input", "Body is not valid JSON") from error


def _etag_response(request: Request, content_hash: str, generated_at: str, make_response):
    etag = f'"{content_hash}"'
    headers = {"ETag": etag, "X-Generated-At": generated_at, "Cache-Control": "no-cache"}
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and etag in [value.strip() for value in if_none_match.split(",")]:
        return Response(status_code=304, headers=headers)
    response = make_response()
    response.headers.update(headers)
    return response


def create_app(configuration: GithubUIConfigurationPolicy, monitor: GithubUIMonitor) -> FastAPI:  # pylint: disable=too-many-locals
    """
    FastAPI application.

    :param configuration:
    :param monitor:
    :return:
    """

    # pylint: disable=unused-variable
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SecurityMiddleware, configuration=configuration)
    page_html = PAGE_FILE_PATH.read_text(encoding="utf-8").replace(POLL_PLACEHOLDER,
                                                                   str(int(configuration.page_poll_seconds)))

    @app.exception_handler(RequestError)
    async def request_error_handler(_request: Request, error: RequestError):
        return error_response(error.status_code, error.error, error.detail)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_request: Request, error: StarletteHTTPException):
        code = HTTP_ERROR_CODES.get(error.status_code, "invalid_input")
        return error_response(error.status_code, code, str(error.detail))

    @app.get("/health-check", response_class=PlainTextResponse)
    def health_check():
        return "ok"

    @app.get("/", response_class=HTMLResponse)
    def page():
        return HTMLResponse(page_html, headers={"Cache-Control": "no-cache"})

    @app.get("/api/fragment")
    def fragment(request: Request):
        snapshot = monitor.get_snapshot()
        return _etag_response(request, renderer.content_hash(snapshot), format_utc(snapshot.generated_at),
                              lambda: HTMLResponse(renderer.render_fragment(snapshot)))

    @app.get("/api/state")
    def state(request: Request):
        snapshot = monitor.get_snapshot()
        data = renderer.build_state(snapshot)
        return _etag_response(request, data["content_hash"], data["generated_at"], lambda: JSONResponse(data))

    @app.get("/api/summary")
    def summary():
        return renderer.build_summary(monitor.get_snapshot())

    @app.get("/api/items")
    def list_items():
        return [item.to_dict() for item in monitor.get_items()]

    @app.post("/api/items")
    async def add_items(request: Request):
        body = await read_json(request)
        raw_items = body["items"] if isinstance(body, dict) and "items" in body else [body]
        if not isinstance(raw_items, list) or not raw_items:
            return error_response(422, "invalid_input", "items must be a non empty list")
        items, errors = [], []
        for index, raw_item in enumerate(raw_items):
            try:
                items.append(MonitoredItem.from_dict(raw_item))
            except (InvalidItemError, TypeError) as error:
                errors.append(f"items[{index}]: {error}")
        if errors:
            return error_response(422, "invalid_input", "; ".join(errors))
        try:
            result = monitor.add_items(items)
        except TooManyItemsError as error:
            return error_response(409, "too_many_items", str(error))
        return {"items": [{"item_id": item_id, "created": created} for item_id, created in result]}

    @app.patch("/api/items/{item_id}")
    async def update_item(item_id: str, request: Request):
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) - {"description", "since"}:
            return error_response(422, "invalid_input", "body may only contain description and since")
        try:
            since = UNCHANGED
            if "since" in body:
                since = None if body["since"] is None else parse_since(body["since"])
            description = body.get("description")
            if "description" in body and description is None:
                raise InvalidItemError("description must be a string of 1-200 characters")
            item = monitor.update_item(item_id, description=description, since=since)
        except KeyError:
            return error_response(404, "not_found", "item not found")
        except InvalidItemError as error:
            return error_response(422, "invalid_input", str(error))
        return item.to_dict()

    @app.delete("/api/items/{item_id}")
    def remove_item(item_id: str):
        return {"removed": monitor.remove_item(item_id)}

    @app.delete("/api/items")
    def clear_items():
        return {"removed": monitor.clear_items()}

    @app.put("/api/since")
    async def set_since(request: Request):
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"since"}:
            return error_response(422, "invalid_input", 'body must be {"since": "<ISO 8601>"}')
        try:
            since = parse_since(body["since"])
        except InvalidItemError as error:
            return error_response(422, "invalid_input", str(error))
        monitor.set_since(since)
        return {"since": format_utc(since)}

    @app.post("/api/refresh", status_code=202)
    def refresh():
        monitor.refresh_now()
        return {"scheduled": True}

    return app


def main():
    """
    Load the configuration from the environment, start the monitor and the server.
    Exit code 2 on missing or invalid configuration.

    :return:
    """

    configuration = GithubUIConfigurationPolicy()
    try:
        configuration.init_from_environ()
        configuration.validate()
    except ValueError as error:
        logger.error(f"Invalid configuration: {error}")
        sys.exit(2)

    monitor = GithubUIMonitor(configuration)
    monitor.start()
    try:
        uvicorn.run(create_app(configuration, monitor), host=configuration.host, port=configuration.port,
                    server_header=False)
    finally:
        monitor.stop()


if __name__ == "__main__":
    main()
