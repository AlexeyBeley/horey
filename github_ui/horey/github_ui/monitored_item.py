"""
Monitored item: repository + workflow + optional filters.
"""

import hashlib
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone


class InvalidItemError(ValueError):
    """
    Invalid monitored item input.
    """


REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
WORKFLOW_FILE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}\.ya?ml$")
EVENT_PATTERN = re.compile(r"^[a-z_]{1,50}$")
WHITESPACE_PATTERN = re.compile(r"\s")

FIELDS = ("repo", "workflow_file", "description", "branch", "event", "title_contains", "since")
UNCHANGED = object()


def parse_since(value) -> datetime:
    """
    ISO 8601 string or datetime -> tz-aware UTC datetime, truncated to seconds. Naive values are UTC.

    :param value:
    :return:
    """

    if isinstance(value, datetime):
        ret = value
    elif isinstance(value, str):
        try:
            ret = datetime.fromisoformat(value.strip())
        except ValueError as error:
            raise InvalidItemError("since must be an ISO 8601 date time, e.g. 2026-01-01T00:00:00Z") from error
    else:
        raise InvalidItemError("since must be an ISO 8601 string")
    if ret.tzinfo is None:
        ret = ret.replace(tzinfo=timezone.utc)
    return ret.astimezone(timezone.utc).replace(microsecond=0)


def format_utc(value: datetime | None) -> str | None:
    """
    UTC datetime -> "2026-01-01T00:00:00Z".

    :param value:
    :return:
    """

    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _optional_str(name, value, max_length):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise InvalidItemError(f"{name} must be a string")
    if len(value) > max_length:
        raise InvalidItemError(f"{name} must be at most {max_length} characters")
    return value


def _validate_description(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        raise InvalidItemError("description must be a string of 1-200 characters")
    return value


@dataclass(frozen=True)
class MonitoredItem:
    """
    Immutable. update_item replaces the item by a copy with the new description/since (with_changes).
    """

    repo: str
    workflow_file: str
    description: str
    branch: str | None = None
    event: str | None = None
    title_contains: str | None = None
    since: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.repo, str) or not REPO_PATTERN.match(self.repo):
            raise InvalidItemError("repo must match ^[A-Za-z0-9._-]{1,100}$")
        if not isinstance(self.workflow_file, str) or not WORKFLOW_FILE_PATTERN.match(self.workflow_file):
            raise InvalidItemError("workflow_file must be a file name like build.yml")
        _validate_description(self.description)
        branch = _optional_str("branch", self.branch, 255)
        if branch is not None and WHITESPACE_PATTERN.search(branch):
            raise InvalidItemError("branch must not contain whitespace")
        event = _optional_str("event", self.event, 50)
        if event is not None and not EVENT_PATTERN.match(event):
            raise InvalidItemError("event must match ^[a-z_]{1,50}$")
        title_contains = _optional_str("title_contains", self.title_contains, 200)
        since = None if self.since is None else parse_since(self.since)
        object.__setattr__(self, "branch", branch)
        object.__setattr__(self, "event", event)
        object.__setattr__(self, "title_contains", title_contains)
        object.__setattr__(self, "since", since)

    @classmethod
    def from_dict(cls, dict_src) -> "MonitoredItem":
        """
        Build from a request JSON object.

        :param dict_src:
        :return:
        """

        if not isinstance(dict_src, dict):
            raise InvalidItemError("item must be a JSON object")
        unknown = sorted(set(dict_src) - set(FIELDS))
        if unknown:
            raise InvalidItemError(f"unknown fields: {', '.join(unknown)}")
        for name in ("repo", "workflow_file", "description"):
            if name not in dict_src:
                raise InvalidItemError(f"{name} is required")
        return cls(**dict_src)

    @property
    def item_id(self) -> str:
        """
        First 12 hex chars of sha256("repo|workflow_file|branch|event|title_contains").

        :return:
        """

        key = "|".join(value or "" for value in (self.repo, self.workflow_file, self.branch, self.event,
                                                 self.title_contains))
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def effective_since(self, global_since: datetime) -> datetime:
        """
        Per item since if set, else the global since.

        :param global_since:
        :return:
        """

        return self.since if self.since is not None else global_since

    def with_changes(self, description=None, since=UNCHANGED) -> "MonitoredItem":
        """
        Copy with a new description and/or since (None clears the override).

        :param description:
        :param since:
        :return:
        """

        changes = {}
        if description is not None:
            changes["description"] = description
        if since is not UNCHANGED:
            changes["since"] = since
        return replace(self, **changes)

    def to_dict(self) -> dict:
        """
        JSON-able dict with item_id.

        :return:
        """

        return {"item_id": self.item_id, "repo": self.repo, "workflow_file": self.workflow_file,
                "description": self.description, "branch": self.branch, "event": self.event,
                "title_contains": self.title_contains, "since": format_utc(self.since)}
