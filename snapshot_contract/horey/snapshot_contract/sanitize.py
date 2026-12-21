"""
What a snapshot writes never holds a secret or an email address: credentials in URLs and secret looking settings are
redacted, email addresses replaced by a consistent hash (so a changed value still shows), secrets that must stay
comparable (webhook URLs, tokens) stored as their host and a sha256.

And the masking of volatile values before texts are compared (request ids, trace ids, UUIDs, timestamps, durations): the
files keep the raw texts. A product adds its own volatile patterns with a MaskProfile, without changing the defaults.
"""

import dataclasses
import functools
import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from horey.snapshot_contract.hashing import sha256_text, short_hash

EMAIL_REGEX = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
URL_REGEX = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
URL_USERINFO_REGEX = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/?#@\s]+@")
URL_PARAMETER_REGEX = re.compile(r"([?&;])([^=&#;\s]+)=([^&#;\s]*)")
# URL query parameters whose value is a credential. Dashboard variable links ("var-<name>") are never redacted.
CREDENTIAL_PARAMETER_REGEX = re.compile(r"(?i)^(?:[\w.-]*[_.-])?(?:access_?|api_?|private_?|client_?|refresh_?|session_?)?"
                                        r"(?:token|password|passwd|pwd|secret|key|apikey|signature|sig|auth|authorization|credentials?)$")
# Settings keys that are dropped.
SECRET_KEY_REGEX = re.compile(r"(?i)password|secret|token|key|credential|private")
# The tool outputs' redaction (output.redact_message): user:password@ in URLs and secret looking URL parameters.
URL_CREDENTIALS_REGEX = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
SECRET_PARAMETER_REGEX = re.compile(r"(?i)\b((?:access_?)?token|api_?key|key|secret|password|passwd|signature|sig|auth)=[^&\s\"']+")
SECRET_TEXT_ASSIGNMENT_REGEX = re.compile(r"(?i)\b((?:access_?|api_?|client_?|refresh_?)?(?:token|password|passwd|pwd|secret|api_?key|apikey|"
                                          r"signature|sig|auth))(\s*=\s*)(\"[^\"]*\"|'[^']*'|[^\s&,;\"')]+)")
SECRET_TEXT_COLON_REGEX = re.compile(r"(?i)\b(password|passwd|secret|token|api_?key)(\s*:\s+)(\"[^\"]*\"|'[^']*'|[^\s,;\"')]+)")
REDACTED = "[redacted]"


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


def secret_fingerprint(value: Any) -> dict[str, Any] | None:
    """
    A secret that must stay comparable (a webhook URL, a token): its host (URLs only) and the sha256 of the value, never
    the value itself.

    :param value:
    :return: {"host", "sha256"}, None for None or ""
    """

    if value in (None, ""):
        return None
    text = str(value)
    host = None
    if "://" in text:
        try:
            host = urlsplit(text).hostname
        except ValueError:
            host = None
    return {"host": host, "sha256": sha256_text(text)}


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
def _compiled_patterns(extra_patterns: tuple[str, ...], profile_patterns: tuple[tuple[str, str, str], ...] = ()) -> tuple[tuple[re.Pattern[str], str], ...]:
    """
    DEFAULT_MASK_PATTERNS, a profile's patterns and the extra regexes (replaced with "<masked>"), compiled.

    :param extra_patterns:
    :param profile_patterns: (name, regex, replacement), applied after the defaults
    :return:
    """

    compiled = [(re.compile(pattern), replacement) for _, pattern, replacement in DEFAULT_MASK_PATTERNS + profile_patterns]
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


@dataclasses.dataclass(frozen=True)
class MaskProfile:
    """
    A product's volatile values on top of DEFAULT_MASK_PATTERNS, e.g. node, shard or task ids: patterns of (name, regex,
    replacement), applied after the defaults. The defaults themselves never change.
    """

    name: str
    patterns: tuple[tuple[str, str, str], ...] = ()

    def mask(self, text: Any, extra_patterns: Iterable[str] = ()) -> str:
        """
        mask_volatile with the profile's patterns.

        :param text:
        :param extra_patterns: more regexes, each match replaced with "<masked>"
        :return:
        """

        result = "" if text is None else str(text)
        for regex, replacement in _compiled_patterns(tuple(extra_patterns), self.patterns):
            result = regex.sub(replacement, result)
        return result
