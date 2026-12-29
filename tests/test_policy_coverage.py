"""Tripwires for known core/policy.py table drift (issues #176, #180).

core/policy.py is a protected referee file (AGENTS.md); the corrections
are proposed for owner review in
docs/engineering/POLICY_PATCH_PROPOSAL.md (hunks 4-5) and applied through
core/self_change.py. Until then these tests pin the CURRENT drift
exactly:

- policy table keys that name no real tool action (computer_settings,
  desktop_control, video_player), and
- discovered tools with no classification in any policy table.

Any change in either direction — a new tool appearing unclassified, a
table key being fixed or broken — fails here on purpose, and the sets
below are updated deliberately as part of applying the proposal. This is
the same tripwire pattern as CentralPolicyLimitationTests in
tests/test_boundary_guard.py.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from actions import computer_settings as settings_tool
from actions import desktop as desktop_tool
from actions import video_player as video_tool
from core import policy
from core.action_loader import discover_actions

ROOT = Path(__file__).resolve().parents[1]

# Table keys naming no real action today (issue #176).
KNOWN_INVALID_COMPUTER_SETTINGS = {
    "brightness", "do_not_disturb", "hibernate", "lock", "night_light",
    "reboot", "set_volume", "sign_out", "sleep", "uninstall", "volume",
    "wallpaper",
}
KNOWN_INVALID_DESKTOP = {"screenshot"}
KNOWN_INVALID_VIDEO = {"pause", "seek"}

# Discovered tools in no policy table at all (issue #180).
KNOWN_UNCLASSIFIED = {
    "capability_guide", "curriculum", "health_center", "media_control",
    "philosophy", "reasoning", "situation_report", "skill_guide",
    "web_read",
}

DESKTOP_REAL_ACTIONS = {
    "wallpaper", "wallpaper_url", "current_wallpaper", "organize",
    "clean", "list", "stats",
}
VIDEO_REAL_ACTIONS = {"play", "stop", "mute", "unmute"}


class InvalidTableKeyTripwires(unittest.TestCase):
    def test_computer_settings_invalid_keys_are_exactly_the_known_set(self):
        real = set(settings_tool.ACTION_MAP) | set(settings_tool._VALUE_ACTIONS)
        invalid = set(policy._ACTION_TIERS["computer_settings"]) - real
        self.assertEqual(invalid, KNOWN_INVALID_COMPUTER_SETTINGS)

    def test_desktop_control_invalid_keys_are_exactly_the_known_set(self):
        invalid = set(policy._ACTION_TIERS["desktop_control"]) - DESKTOP_REAL_ACTIONS
        self.assertEqual(invalid, KNOWN_INVALID_DESKTOP)

    def test_video_player_invalid_keys_are_exactly_the_known_set(self):
        invalid = set(policy._ACTION_TIERS["video_player"]) - VIDEO_REAL_ACTIONS
        self.assertEqual(invalid, KNOWN_INVALID_VIDEO)

    def test_real_actions_exist_in_their_tools(self):
        # Guards the tripwire inputs themselves against tool-side renames.
        for name in ("volume_up", "brightness_down",
                     "toggle_wifi", "lock_screen"):
            self.assertIn(name, settings_tool.ACTION_MAP)
        self.assertIn("volume_set", settings_tool._VALUE_ACTIONS)
        desktop_src = (ROOT / "actions" / "desktop.py").read_text(
            encoding="utf-8")
        for name in DESKTOP_REAL_ACTIONS:
            self.assertIn(f'action == "{name}"', desktop_src)
        video_desc = video_tool.TOOL["parameters"]["properties"][
            "action"]["description"]
        for name in VIDEO_REAL_ACTIONS:
            self.assertIn(f"'{name}'", video_desc)


class DiscoveredToolCoverageTripwire(unittest.TestCase):
    def test_unclassified_discovered_tools_are_exactly_the_known_nine(self):
        registry = discover_actions(
            ROOT / "actions", logger=lambda *a: None)
        classified = (
            set(policy.OBSERVE_TOOLS) | set(policy.ROUTINE_TOOLS)
            | set(policy.GUARDED_TOOLS) | set(policy.SENSOR_TOOLS)
            | set(policy._GUARDED_REASONS) | set(policy._ACTION_TIERS)
            | set(policy.BYPASS_TOOLS))
        self.assertEqual(registry.names() - classified, KNOWN_UNCLASSIFIED)


if __name__ == "__main__":
    unittest.main()
