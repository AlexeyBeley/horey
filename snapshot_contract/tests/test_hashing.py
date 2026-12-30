"""
Testing horey.snapshot_contract.hashing: canonical JSON and hashes. Offline.
"""

import pytest

from horey.snapshot_contract.hashing import canonical_json, json_sha256, sha256_text, short_hash

# pylint: disable= missing-function-docstring


@pytest.mark.unit
def test_canonical_json_ignores_key_order() -> None:
    assert canonical_json({"b": 1, "a": [1, {"d": None, "c": "é"}]}) == '{"a":[1,{"c":"é","d":null}],"b":1}'
    assert json_sha256({"a": 1, "b": 2}) == json_sha256({"b": 2, "a": 1})


@pytest.mark.unit
def test_hashes() -> None:
    assert sha256_text("horey") == "a1572808e17ae0bb0e9b485f0893dc82084e3a31f7126a0d8855edfb96445871"
    assert short_hash("value-horey") == sha256_text("value-horey")[:10]
    assert short_hash({"key": "value-horey"}, 6) == json_sha256({"key": "value-horey"})[:6]
