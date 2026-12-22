"""
Testing horey.snapshot_contract.diff (JSON comparison) and versions (parse, requirements), and CompareOptionsBase.
Offline.
"""

import pytest

from horey.snapshot_contract.diff import changes_message, json_diff, values_equal
from horey.snapshot_contract.model import CompareOptionsBase
from horey.snapshot_contract.versions import version_satisfies

# pylint: disable= missing-function-docstring


@pytest.mark.unit
def test_values_equal_and_json_diff() -> None:
    assert values_equal(1, 1.0) and not values_equal(True, 1) and not values_equal("1", 1) and values_equal(None, None)
    changes = json_diff({"a": 1, "b": {"c": [1, 2]}, "d": "x"}, {"a": 1.0, "b": {"c": [1, 3, 4]}, "e": True})
    assert changes == [{"path": "b.c[1]", "before": 2, "after": 3, "change": "changed"}, {"path": "b.c[2]", "before": None, "after": 4, "change": "added"},
                       {"path": "d", "before": "x", "after": None, "change": "removed"}, {"path": "e", "before": None, "after": True, "change": "added"}]
    assert changes_message(changes) == "b.c[1], b.c[2], d, e"
    assert changes_message([{"path": f"p{index}.a.b.c"} for index in range(7)], limit=2) == "p0.a.b, p1.a.b and 5 more"
    assert len(json_diff(list(range(500)), list(range(1, 501)))) == 200


@pytest.mark.unit
@pytest.mark.parametrize("version, requirement, expected", [
    ("13.4.0", ">=10.0.0 <13.0.0", False), ("12.2.1", ">=10.0.0 <13.0.0", True), ("11.3.0", "^11.0.0", True), ("12.0.0", "^11.0.0", False),
    ("3.9.0", "~3.9.0", True), ("3.10.0", "~3.9.0", False), ("3.9.0", "3.x || 4.x", True), ("5.0.0", "3.x || 4.x", False),
    ("x", ">=1.0.0", None), ("3.9.0", "not a requirement", None),
])
def test_version_satisfies(version: str, requirement: str, expected: bool | None) -> None:
    assert version_satisfies(version, requirement) is expected


@pytest.mark.unit
def test_compare_options_base() -> None:
    options = CompareOptionsBase(severity_overrides={"category_horey": "minor"})
    options.validate(("category_horey",))
    with pytest.raises(ValueError, match="Invalid severity_overrides"):
        CompareOptionsBase(severity_overrides={"unknown_horey": "minor"}).validate(("category_horey",))
    with pytest.raises(ValueError, match="Invalid severity_overrides"):
        CompareOptionsBase(severity_overrides={"category_horey": "fatal"}).validate()
    with pytest.raises(ValueError, match="tolerance_relative must be a number >= 0"):
        CompareOptionsBase(tolerance_relative=-1).validate()
    assert options.to_dict()["mask"] is True
