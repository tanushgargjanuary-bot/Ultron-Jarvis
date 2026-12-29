"""Isolated deterministic-engine defaults; MARK owns all provider configuration."""

from pathlib import Path

MAX_PLAN_STEPS = 10
MAX_RETRIES_PER_STEP = 3
COMMAND_TIMEOUT_SECONDS = 30
JARVIS_PERSONA_PROMPT = (
    "Report observations accurately; never claim an unverified goal is complete."
)
SCREENSHOTS_DIR = Path.home() / ".custom-mark-jarvis" / "screenshots"
