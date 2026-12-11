from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable


@dataclass
class Reminder:
    id: str
    message: str
    duration_seconds: int
    repeat: bool
    created_at: float = field(default_factory=time.time)
    next_trigger_at: float = 0.0
    _task: asyncio.Task | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        remaining = max(0, int(round(self.next_trigger_at - time.time())))
        return {
            "id": self.id,
            "message": self.message,
            "duration_seconds": self.duration_seconds,
            "repeat": self.repeat,
            "remaining_seconds": remaining,
        }


class ReminderManager:
    """Async reminder scheduler that invokes a callback when timers fire."""

    def __init__(self, on_trigger: Callable[[Reminder], Awaitable[None]]):
        self._on_trigger = on_trigger
        self._reminders: dict[str, Reminder] = {}

    def create(
        self, duration_seconds: int, message: str, repeat: bool = False
    ) -> Reminder:
        duration_seconds = max(1, min(86400, int(duration_seconds)))
        clean_msg = message.strip() or "¡Se acabó el tiempo!"
        reminder_id = uuid.uuid4().hex[:8]
        reminder = Reminder(
            id=reminder_id,
            message=clean_msg,
            duration_seconds=duration_seconds,
            repeat=repeat,
            next_trigger_at=time.time() + duration_seconds,
        )
        reminder._task = asyncio.create_task(self._run_reminder(reminder))
        self._reminders[reminder_id] = reminder
        return reminder

    async def _run_reminder(self, reminder: Reminder) -> None:
        try:
            while True:
                delay = max(0.0, reminder.next_trigger_at - time.time())
                await asyncio.sleep(delay)
                await self._on_trigger(reminder)
                if not reminder.repeat:
                    break
                reminder.next_trigger_at = time.time() + reminder.duration_seconds
        except asyncio.CancelledError:
            return
        finally:
            if not reminder.repeat:
                self._reminders.pop(reminder.id, None)

    def list_active(self) -> list[dict]:
        return [r.to_dict() for r in self._reminders.values()]

    def cancel(self, reminder_id: str) -> bool:
        reminder = self._reminders.pop(reminder_id, None)
        if reminder is None:
            return False
        if reminder._task and not reminder._task.done():
            reminder._task.cancel()
        return True

    def cancel_all(self) -> None:
        for reminder_id in list(self._reminders.keys()):
            self.cancel(reminder_id)
