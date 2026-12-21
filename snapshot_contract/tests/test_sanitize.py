"""
Testing horey.snapshot_contract.sanitize: no secret and no email address in what a snapshot writes, consistent masks,
secret fingerprints, and the masking of volatile values (defaults and product profiles). Offline.
"""

import pytest

from horey.snapshot_contract.sanitize import (MaskProfile, drop_secret_keys, mask_email, mask_identity, mask_volatile, sanitize, sanitize_message,
                                              sanitize_url, secret_fingerprint)

# pylint: disable= missing-function-docstring


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [
    ("api error AccessDenied: RequestID: 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c, status 403", "api error AccessDenied: RequestID: <masked>, status 403"),
    ("api error AccessDenied: RequestID: 4f8a1b2c-3d4e-5f...", "api error AccessDenied: RequestID: <masked>"),
    ("operation failed, request id: 1a2b3c4d5e6f", "operation failed, request id: <masked>"),
    ("trace_id=0af7651916cd43dd8448eb211c80319c span_id=b7ad6b7169203331", "trace_id=<masked> span_id=<masked>"),
    ("dashboard 4f8a1b2c-3d4e-5f6a-7b8c-9d0e1f2a3b4c not found", "dashboard <uuid> not found"),
    ("cut uuid 4f8a1b2c-3d4e", "cut uuid <uuid>"),
    ("at 2026-12-20T02:00:00.123Z the query failed", "at <time> the query failed"),
    ("since 1766196300000", "since <epoch>"),
    ("query took 123ms", "query took <duration>"),
    ("context deadline exceeded after 30.001s", "context deadline exceeded after <duration>"),
    ("dial tcp 10.0.1.5:54321: connection refused", "dial tcp 10.0.1.5:<port>: connection refused"),
    ("object at 0xc000123abc", "object at <ptr>"),
    ("account 123456789012 is not authorized", "account 123456789012 is not authorized"),
])
def test_mask_volatile(text: str, expected: str) -> None:
    assert mask_volatile(text) == expected


@pytest.mark.unit
def test_mask_volatile_extra_patterns() -> None:
    assert mask_volatile("shard shard-horey-17 failed", [r"shard-horey-\d+"]) == "shard <masked> failed"


@pytest.mark.unit
def test_mask_profile_adds_patterns_without_changing_the_defaults() -> None:
    profile = MaskProfile("profile_horey", (("node_id", r"\bnode-[A-Za-z0-9_-]{6,}\b", "<node>"),))
    text = "shard 3 on node-AbCdEf123 failed at 2026-12-20T02:00:00Z"
    assert profile.mask(text) == "shard 3 on <node> failed at <time>"
    assert mask_volatile(text) == "shard 3 on node-AbCdEf123 failed at <time>"
    assert profile.mask("task task-horey-7", [r"task-horey-\d+"]) == "task <masked>"


@pytest.mark.unit
def test_sanitize_urls_emails_and_messages() -> None:
    assert sanitize_url("https://user-horey:password-horey@grafana.horey.com/x?token=token-horey&var-key=v&page=2") == \
        "https://[redacted]@grafana.horey.com/x?token=[redacted]&var-key=v&page=2"
    assert sanitize_url("https://es.horey.com?api_key=key-horey&apikey=x&sig=s&from=1") == \
        "https://es.horey.com?api_key=[redacted]&apikey=[redacted]&sig=[redacted]&from=1"
    assert mask_email("User-Horey@horey.com") == mask_email("user-horey@horey.com"), "consistent"
    assert mask_email("user-horey@horey.com") != mask_email("user-horey-2@horey.com")
    assert mask_identity("admin-horey").startswith("user:") and mask_identity(None) is None
    value = sanitize({"text": "contact user-horey@horey.com", "list": ["https://user-horey:password-horey@db.horey.com"], "number": 1})
    assert value == {"text": f"contact {mask_email('user-horey@horey.com')}", "list": ["https://[redacted]@db.horey.com"], "number": 1}
    assert sanitize_message("host=db-horey user=user-horey password=password-horey sslmode=disable") == \
        "host=db-horey user=user-horey password=[redacted] sslmode=disable"
    assert sanitize_message("token: token-horey, secret=\"secret-horey\"") == "token: [redacted], secret=[redacted]"


@pytest.mark.unit
def test_drop_secret_keys() -> None:
    assert drop_secret_keys({"timeInterval": "10s", "token": "token-horey", "nested": {"privateKey": "x", "keep": 1}, "httpHeaderName1": "X-Horey"}) == \
        {"timeInterval": "10s", "nested": {"keep": 1}, "httpHeaderName1": "X-Horey"}


@pytest.mark.unit
def test_secret_fingerprint_keeps_the_host_and_a_hash_only() -> None:
    fingerprint = secret_fingerprint("https://hooks.horey.com/services/token-horey")
    assert fingerprint is not None and fingerprint["host"] == "hooks.horey.com" and "token-horey" not in str(fingerprint)
    assert fingerprint == secret_fingerprint("https://hooks.horey.com/services/token-horey"), "comparable"
    assert secret_fingerprint("token-horey")["host"] is None  # type: ignore[index]
    assert secret_fingerprint("") is None and secret_fingerprint(None) is None
