"""
Today's playtime for one Batocera box.

The box reports each finished game on last_session, but no daily total; Home
Assistant adds those up itself, and so does this. Finished sessions are kept
in a small file in the driver's config folder, so a restart keeps the count.
The day follows the container's time zone: set TZ in docker-compose.yml.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import json
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)


class PlaytimeLog:
    """Seconds played today: finished sessions, plus the game running now."""

    def __init__(self, box_id: str) -> None:
        """Load today's sessions from disk, if the file is from today."""
        self._path = Path(os.getenv("UC_CONFIG_HOME", ".")) / "playtime" / f"{box_id}.json"
        self._day = date.today().isoformat()
        self._sessions: dict[str, int] = {}
        self._load()

    def add_session(self, last_session: dict[str, Any]) -> None:
        """
        Count a finished session from last_session, once.

        The message is retained, so it arrives again after every reconnect: a
        session is known by its start and end time and never counted twice. It
        counts towards the day it ended on, in local time.
        """
        started_at, ended_at = last_session.get("started_at"), last_session.get("ended_at")
        seconds = last_session.get("seconds")
        if not isinstance(started_at, str) or not isinstance(ended_at, str) or not isinstance(seconds, int):
            return
        ended = _parse_time(ended_at)
        if ended is None:
            return
        self._roll_over()
        if ended.astimezone().date().isoformat() != self._day:
            return
        key = f"{started_at}/{ended_at}"
        if key not in self._sessions:
            self._sessions[key] = max(seconds, 0)
            self._save()

    def minutes_today(self, running_since: str | None) -> int:
        """Return whole minutes played today, the game running now included."""
        self._roll_over()
        seconds = sum(self._sessions.values())
        started = _parse_time(running_since) if running_since else None
        if started is not None:
            now = datetime.now().astimezone()
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            seconds += max(0, int((now - max(started, midnight)).total_seconds()))
        return seconds // 60

    def _roll_over(self) -> None:
        """Start a new day's count after midnight."""
        today = date.today().isoformat()
        if today != self._day:
            self._day, self._sessions = today, {}
            self._save()

    def _load(self) -> None:
        """Read the file, keeping it only if it is from today."""
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(saved, dict) and saved.get("day") == self._day and isinstance(saved.get("sessions"), dict):
            self._sessions = {
                str(key): int(value) for key, value in saved["sessions"].items() if isinstance(value, int)
            }

    def _save(self) -> None:
        """Write the file whole, so a half-written one is never read."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial = self._path.with_suffix(".part")
            partial.write_text(json.dumps({"day": self._day, "sessions": self._sessions}), encoding="utf-8")
            partial.replace(self._path)
        except OSError as err:
            _LOG.warning("Could not save today's playtime to %s: %s", self._path, err)


def _parse_time(text: str) -> datetime | None:
    """Parse an ISO 8601 time with its UTC offset, or return None."""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None
