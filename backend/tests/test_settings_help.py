"""Every setting is explained on the Settings page (the user asked for it; a new setting can't ship bare)."""

from __future__ import annotations

from ticklock.config_schema import RuntimeSettings
from ticklock.settings_help import GROUPS, HELP, bounds, leaf_paths

UNITS = {"pct", "cents", "price", "sigma", "contracts", "count", "seconds", "mmss", "ms", "usd", "ratio", "text",
         "list", "bool"}


def test_every_setting_has_help_and_no_help_is_orphaned() -> None:
    paths = leaf_paths(RuntimeSettings().model_dump(mode="json"))
    assert [p for p in paths if p not in HELP] == []
    assert [p for p in HELP if p not in paths] == []


def test_help_entries_are_complete() -> None:
    for path, h in HELP.items():
        assert h["group"] in GROUPS, path
        assert h["unit"] in UNITS, path
        assert h["label"] and len(h["what"]) >= 20, path
        if h["unit"] in {"pct", "cents", "price", "sigma", "contracts", "count", "seconds", "mmss", "ms", "ratio"} \
                and path != "macro_events":
            assert h["higher"] and h["lower"], f"{path}: say what raising and lowering it does"


def test_bounds_come_from_the_schema() -> None:
    b = bounds()
    assert b["thresholds.lean"] == {"minimum": 0.5, "maximum": 0.9}
    assert b["sizing.preset"]["options"] == ["conservative", "balanced", "aggressive", "custom"]
    assert "maximum" in b["limits.daily_loss"]
