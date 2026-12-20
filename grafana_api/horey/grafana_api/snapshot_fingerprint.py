"""
Snapshot helpers: canonical JSON and hashes, data frame fingerprints and raw rows, masking of volatile values before
comparing texts (request ids, trace ids, UUIDs, timestamps, durations), and the sanitizing of everything a snapshot
writes to disk: no secrets (credentials in URLs, secret looking settings) and no email addresses (a consistent hash
instead, so a changed value still shows).
"""

import functools
import hashlib
import json
import math
import re
from typing import Any, Iterable

# Floats are compared and hashed on 12 significant digits.
SIGNIFICANT_DIGITS = 12
MAX_DISTINCT_STRINGS = 1000
EMAIL_REGEX = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
URL_REGEX = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
URL_USERINFO_REGEX = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/?#@\s]+@")
URL_PARAMETER_REGEX = re.compile(r"([?&;])([^=&#;\s]+)=([^&#;\s]*)")
# URL query parameters whose value is a credential. Grafana's own "var-<name>" links are never redacted.
CREDENTIAL_PARAMETER_REGEX = re.compile(r"(?i)^(?:[\w.-]*[_.-])?(?:access_?|api_?|private_?|client_?|refresh_?|session_?)?"
                                        r"(?:token|password|passwd|pwd|secret|key|apikey|signature|sig|auth|authorization|credentials?)$")
# Data source jsonData keys that are dropped.
SECRET_KEY_REGEX = re.compile(r"(?i)password|secret|token|key|credential|private")
REDACTED = "[redacted]"
# Frame meta that tells a log frame.
LOG_FRAME_TYPES = ("log-lines", "logs")


def canonical_json(value: Any) -> str:
    """
    JSON with sorted keys and no whitespace: equal values give equal texts.

    :param value:
    :return:
    """

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_text(text: str) -> str:
    """
    sha256 hex digest of a text.

    :param text:
    :return:
    """

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_sha256(value: Any) -> str:
    """
    sha256 of the canonical JSON of a value.

    :param value:
    :return:
    """

    return sha256_text(canonical_json(value))


def short_hash(value: Any, length: int = 10) -> str:
    """
    The first characters of json_sha256 of a value (of a string: of the string itself).

    :param value:
    :param length:
    :return:
    """

    return (sha256_text(value) if isinstance(value, str) else json_sha256(value))[:length]


# Sanitizing: what a snapshot writes never holds a secret or an email address.

def mask_email(email: str) -> str:
    """
    An email address replaced by a consistent hash: the same address always gives the same mask.

    :param email:
    :return: e.g. "[email:3fa2c1d4e5]"
    """

    return f"[email:{short_hash(email.lower())}]"


def mask_identity(value: Any) -> Any:
    """
    A login or an email address of a person (createdBy, updatedBy) replaced by a consistent hash.

    :param value:
    :return: e.g. "user:3fa2c1d4e5", None and "" unchanged
    """

    if value in (None, ""):
        return value
    return f"user:{short_hash(str(value).lower())}"


def _sanitize_url_parameters(url: str) -> str:
    """
    The credential looking query parameters of a URL redacted.

    :param url:
    :return:
    """

    def replace(match: re.Match[str]) -> str:
        name = match.group(2)
        if name.lower().startswith("var-") or CREDENTIAL_PARAMETER_REGEX.match(name) is None or not match.group(3):
            return match.group(0)
        return f"{match.group(1)}{name}={REDACTED}"

    return URL_PARAMETER_REGEX.sub(replace, url)


def sanitize_url(url: str) -> str:
    """
    A URL without its user info (user:password@) and with the credential looking query parameters redacted.

    :param url:
    :return:
    """

    return _sanitize_url_parameters(URL_USERINFO_REGEX.sub(rf"\1{REDACTED}@", url))


def sanitize_text(text: str) -> str:
    """
    The URLs in a text sanitized (sanitize_url), the email addresses masked (mask_email).

    :param text:
    :return:
    """

    if "://" in text:
        text = URL_REGEX.sub(lambda match: sanitize_url(match.group(0)), text)
    if "@" in text:
        text = EMAIL_REGEX.sub(lambda match: mask_email(match.group(0)), text)
    return text


SECRET_TEXT_ASSIGNMENT_REGEX = re.compile(r"(?i)\b((?:access_?|api_?|client_?|refresh_?)?(?:token|password|passwd|pwd|secret|api_?key|apikey|"
                                          r"signature|sig|auth))(\s*=\s*)(\"[^\"]*\"|'[^']*'|[^\s&,;\"')]+)")
SECRET_TEXT_COLON_REGEX = re.compile(r"(?i)\b(password|passwd|secret|token|api_?key)(\s*:\s+)(\"[^\"]*\"|'[^']*'|[^\s,;\"')]+)")


def sanitize_message(text: Any) -> str:
    """
    A message written by a system (an error, a warning, a health message): sanitize_text, plus the values of
    password=..., token=..., secret: ... and similar assignments redacted.

    :param text:
    :return:
    """

    result = sanitize_text("" if text is None else str(text))
    result = SECRET_TEXT_ASSIGNMENT_REGEX.sub(lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}", result)
    return SECRET_TEXT_COLON_REGEX.sub(lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}", result)


def sanitize(value: Any) -> Any:
    """
    Every string of a value (keys too) sanitized, recursively. Applied to every document a snapshot writes.

    :param value:
    :return: a new value
    """

    if isinstance(value, str):
        return sanitize_text(value) if ("@" in value or "://" in value) else value
    if isinstance(value, dict):
        return {sanitize(key) if isinstance(key, str) else key: sanitize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return value


def drop_secret_keys(value: Any) -> Any:
    """
    A settings dict without the keys that look like secrets (password, secret, token, key, credential, private),
    recursively.

    :param value:
    :return: a new value
    """

    if isinstance(value, dict):
        return {key: drop_secret_keys(item) for key, item in value.items() if not SECRET_KEY_REGEX.search(str(key))}
    if isinstance(value, list):
        return [drop_secret_keys(item) for item in value]
    return value


# Masking of volatile values before texts are compared (the files keep the raw texts).

DEFAULT_MASK_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("aws_request_id", r"(?i)\b(request[ _-]?id|x-amzn-requestid|x-amz-request-id|x-amz-id-2)(\"?\s*[:=]\s*\"?|\s+)"
                       r"[A-Za-z0-9+/=][A-Za-z0-9+/=-]*(?:\.{3}|…)?", r"\1\2<masked>"),
    ("trace_id", r"(?i)\b(trace[ _-]?id|span[ _-]?id|traceparent|x-amzn-trace-id)(\"?\s*[:=]\s*\"?|\s+)[A-Za-z0-9=;:._-]+", r"\1\2<masked>"),
    ("uuid", r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "<uuid>"),
    ("truncated_uuid", r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{1,4}(?:-[0-9a-fA-F]{0,12}){0,3}(?=\.{3}|…|$)", "<uuid>"),
    ("xray_trace_id", r"\b1-[0-9a-f]{8}-[0-9a-f]{24}\b", "<trace>"),
    ("hex_id", r"\b[0-9a-fA-F]{24,64}\b", "<hex>"),
    ("iso_timestamp", r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", "<time>"),
    ("epoch_timestamp", r"\b1\d{9}(?:\d{3}(?:\d{3}(?:\d{3})?)?)?\b", "<epoch>"),
    ("duration", r"(?i)\b(took|duration|elapsed|after|in|timeout of|exceeded)\s+[0-9]+(?:\.[0-9]+)?\s*"
                 r"(?:ns|µs|us|ms|s|m|h|seconds?|milliseconds?|minutes?)\b", r"\1 <duration>"),
    ("go_duration", r"\b(?:\d+h)?(?:\d+m)?\d+\.\d+(?:ms|µs|us|ns|s)\b|\b\d+m\d+(?:\.\d+)?s\b|\b\d+(?:ms|µs|us|ns)\b", "<duration>"),
    ("pointer", r"\b0x[0-9a-fA-F]{6,}\b", "<ptr>"),
    ("ephemeral_port", r"\b(\d{1,3}(?:\.\d{1,3}){3}):\d{4,5}\b", r"\1:<port>"),
)


@functools.lru_cache(maxsize=32)
def _compiled_patterns(extra_patterns: tuple[str, ...]) -> tuple[tuple[re.Pattern[str], str], ...]:
    """
    DEFAULT_MASK_PATTERNS and the extra regexes (replaced with "<masked>"), compiled.

    :param extra_patterns:
    :return:
    """

    compiled = [(re.compile(pattern), replacement) for _, pattern, replacement in DEFAULT_MASK_PATTERNS]
    compiled += [(re.compile(pattern), "<masked>") for pattern in extra_patterns]
    return tuple(compiled)


def mask_volatile(text: Any, extra_patterns: Iterable[str] = ()) -> str:
    """
    A text with its volatile values masked (AWS request ids, also cut ones, trace ids, UUIDs, timestamps, durations,
    pointers, ephemeral ports), so the same error compares equal across captures.

    :param text:
    :param extra_patterns: more regexes, each match replaced with "<masked>"
    :return:
    """

    result = "" if text is None else str(text)
    for regex, replacement in _compiled_patterns(tuple(extra_patterns)):
        result = regex.sub(replacement, result)
    return result


# Data frames.

def frame_fields(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The schema fields of a data frame.

    :param frame:
    :return:
    """

    fields = (frame.get("schema") or {}).get("fields") if isinstance(frame, dict) else None
    return [field if isinstance(field, dict) else {} for field in fields] if isinstance(fields, list) else []


def frame_columns(frame: dict[str, Any]) -> list[list[Any]]:
    """
    The value columns of a data frame, special values (NaN, Inf, -Inf, which JSON carries as null plus "entities")
    put back, one column per field.

    :param frame:
    :return:
    """

    data = (frame.get("data") or {}) if isinstance(frame, dict) else {}
    values = data.get("values") if isinstance(data.get("values"), list) else []
    columns = [list(column) if isinstance(column, list) else [] for column in values]
    columns += [[] for _ in range(len(frame_fields(frame)) - len(columns))]
    entities = data.get("entities") if isinstance(data.get("entities"), list) else []
    for index, entity in enumerate(entities[:len(columns)]):
        if not isinstance(entity, dict):
            continue
        for key, special in (("NaN", math.nan), ("Inf", math.inf), ("NegInf", -math.inf)):
            for row in entity.get(key) or []:
                if isinstance(row, int) and 0 <= row < len(columns[index]):
                    columns[index][row] = special
    return columns


def frame_row_count(frame: dict[str, Any]) -> int:
    """
    The number of rows of a data frame: its longest column.

    :param frame:
    :return:
    """

    return max((len(column) for column in frame_columns(frame)), default=0)


def is_number(value: Any) -> bool:
    """
    An int or float, not a bool.

    :param value:
    :return:
    """

    return isinstance(value, (int, float)) and not isinstance(value, bool)


def canonical_number(value: Any) -> str:
    """
    A number on SIGNIFICANT_DIGITS significant digits, 1 and 1.0 equal, -0 is 0.

    :param value:
    :return:
    """

    number = float(value)
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "Inf" if number > 0 else "-Inf"
    if number == 0:
        return "0"
    return format(number, f".{SIGNIFICANT_DIGITS}g")


def canonical_cell(value: Any, field_type: Any) -> str:
    """
    A frame cell as compared and hashed: times exactly (epoch ms), numbers on 12 significant digits, the rest as JSON.

    :param value:
    :param field_type:
    :return:
    """

    if is_number(value):
        if field_type == "time" and math.isfinite(float(value)):
            return str(int(value))
        return canonical_number(value)
    return canonical_json(value)


def values_hash(fields: list[dict[str, Any]], columns: list[list[Any]]) -> str:
    """
    sha256 over the canonical cells of all the columns, in order.

    :param fields:
    :param columns:
    :return:
    """

    digest = hashlib.sha256()
    for field, column in zip(fields, columns):
        digest.update(("\x1e" + "\x1f".join(canonical_cell(value, field.get("type")) for value in column)).encode("utf-8"))
    return digest.hexdigest()


def numeric_stats(column: list[Any]) -> dict[str, Any]:
    """
    count (finite numbers), null_count, non_finite_count, min, max, sum, avg, first, last.

    :param column:
    :return:
    """

    numbers = [value for value in column if is_number(value) and math.isfinite(float(value))]
    ret: dict[str, Any] = {"count": len(numbers), "null_count": sum(1 for value in column if value is None)}
    non_finite = sum(1 for value in column if is_number(value) and not math.isfinite(float(value)))
    if non_finite:
        ret["non_finite_count"] = non_finite
    if numbers:
        total = math.fsum(numbers)
        ret.update({"min": min(numbers), "max": max(numbers), "sum": total, "avg": total / len(numbers),
                    "first": numbers[0], "last": numbers[-1]})
    return ret


def field_stats(field_type: Any, column: list[Any]) -> dict[str, Any]:
    """
    Statistics of one column. number: numeric_stats; time: first, last; string: distinct count (capped) and a hash;
    other types: count, null_count and a hash.

    :param field_type:
    :param column:
    :return:
    """

    if field_type == "number":
        return numeric_stats(column)
    present = [value for value in column if value is not None]
    ret: dict[str, Any] = {"count": len(present), "null_count": len(column) - len(present)}
    if field_type == "time":
        times = [value for value in present if is_number(value)]
        if times:
            ret.update({"first": times[0], "last": times[-1]})
        return ret
    if field_type == "string":
        distinct = len({str(value) for value in present})
        ret["distinct"] = min(distinct, MAX_DISTINCT_STRINGS)
        if distinct > MAX_DISTINCT_STRINGS:
            ret["distinct_capped"] = True
    ret["hash"] = sha256_text("\x1f".join(canonical_cell(value, field_type) for value in column))[:16]
    return ret


def is_logs_frame(frame: dict[str, Any]) -> bool:
    """
    A frame of log lines: meta preferredVisualisationType "logs" or type "log-lines".

    :param frame:
    :return:
    """

    meta = ((frame.get("schema") or {}).get("meta") or {}) if isinstance(frame, dict) else {}
    return meta.get("preferredVisualisationType") == "logs" or meta.get("type") in LOG_FRAME_TYPES


def series_key(fingerprint: dict[str, Any]) -> str:
    """
    What identifies a series across snapshots: the frame name and the labels of its fields.

    :param fingerprint: fingerprint_frame
    :return:
    """

    labels: dict[str, Any] = {}
    for field in fingerprint.get("fields") or []:
        labels.update(field.get("labels") or {})
    return canonical_json([fingerprint.get("name"), labels])


def fingerprint_frame(frame: dict[str, Any], ref_id: Any) -> dict[str, Any]:
    """
    A compact, comparable description of a data frame: name, refId, meta (executedQueryString,
    preferredVisualisationType, type), the fields (name, type, labels, unit, displayName, statistics), the row count,
    a schema hash and a values hash.

    :param frame:
    :param ref_id:
    :return:
    """

    schema = (frame.get("schema") or {}) if isinstance(frame, dict) else {}
    fields, columns = frame_fields(frame), frame_columns(frame)
    meta = schema.get("meta") if isinstance(schema.get("meta"), dict) else {}
    field_fingerprints = []
    for field, column in zip(fields, columns):
        config = field.get("config") if isinstance(field.get("config"), dict) else {}
        fingerprint: dict[str, Any] = {"name": field.get("name"), "type": field.get("type"), "labels": field.get("labels") or {},
                                       "stats": field_stats(field.get("type"), column)}
        for key, source in (("unit", config.get("unit")), ("display_name", config.get("displayName") or config.get("displayNameFromDS"))):
            if source not in (None, ""):
                fingerprint[key] = source
        field_fingerprints.append(fingerprint)
    ret: dict[str, Any] = {"name": schema.get("name"), "ref_id": ref_id, "fields": field_fingerprints,
                           "row_count": max((len(column) for column in columns), default=0),
                           "schema_hash": json_sha256([[field.get("name"), field.get("type"), field.get("labels") or {}] for field in fields])[:16],
                           "values_hash": values_hash(fields, columns)[:32]}
    frame_meta = {key: meta[key] for key in ("executedQueryString", "preferredVisualisationType", "type") if meta.get(key) not in (None, "")}
    if frame_meta:
        ret["meta"] = frame_meta
    if is_logs_frame(frame):
        ret["logs"] = True
    return ret


def newest_first(frame: dict[str, Any], columns: list[list[Any]]) -> bool:
    """
    Whether the frame's time column is descending: then its first rows are the newest.

    :param frame:
    :param columns:
    :return:
    """

    time_index = next((index for index, field in enumerate(frame_fields(frame)) if field.get("type") == "time"), None)
    times = columns[time_index] if time_index is not None and time_index < len(columns) else []
    return len(times) > 1 and is_number(times[0]) and is_number(times[-1]) and times[0] > times[-1]


def keep_newest(columns: list[list[Any]], keep: int, descending: bool) -> list[list[Any]]:
    """
    The newest keep rows of the columns.

    :param columns:
    :param keep:
    :param descending: the first rows are the newest
    :return:
    """

    if descending:
        return [column[:keep] for column in columns]
    return [column[max(len(column) - keep, 0):] if keep else [] for column in columns]


def frame_rows(frame: dict[str, Any], ref_id: Any, max_rows: int) -> dict[str, Any]:
    """
    The raw rows of a frame, columnar, the newest max_rows kept.

    :param frame:
    :param ref_id:
    :param max_rows:
    :return: {"ref_id", "name", "fields": [{"name", "type"}], "row_count", "rows_stored", "truncated", "columns"}
    """

    columns = frame_columns(frame)
    row_count = max((len(column) for column in columns), default=0)
    descending = newest_first(frame, columns)
    kept = keep_newest(columns, max_rows, descending) if max_rows < row_count else columns
    stored = max((len(column) for column in kept), default=0)
    return {"ref_id": ref_id, "name": ((frame.get("schema") or {}).get("name")),
            "fields": [{"name": field.get("name"), "type": field.get("type")} for field in frame_fields(frame)],
            "row_count": row_count, "rows_stored": stored, "truncated": stored < row_count, "newest_first": descending,
            "columns": [[None if is_number(value) and not math.isfinite(float(value)) else value for value in column] for column in kept]}


def cap_rows_bytes(frames: list[dict[str, Any]], max_bytes: int) -> bool:
    """
    Halve the stored rows of every frame (keeping the newest) until the JSON of all of them fits max_bytes.

    :param frames: frame_rows results, changed in place
    :param max_bytes:
    :return: whether rows were dropped
    """

    cut = False
    while frames and len(canonical_json(frames).encode("utf-8")) > max_bytes:
        if all(frame["rows_stored"] == 0 for frame in frames):
            break
        for frame in frames:
            keep = frame["rows_stored"] // 2
            frame["columns"] = keep_newest(frame["columns"], keep, frame.get("newest_first", False))
            frame["rows_stored"] = keep
            frame["truncated"] = frame["rows_stored"] < frame["row_count"]
        cut = True
    return cut
