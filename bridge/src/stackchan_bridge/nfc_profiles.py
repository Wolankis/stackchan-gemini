from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import yaml


@dataclass
class NfcProfile:
    uid: str
    name: str
    instruction: str
    led_color: tuple[int, int, int] | None = None
    emotion: str | None = None
    gesture: str | None = None


class NfcProfileStore:
    """Loads optional NFC tag UID -> persona/action mappings from YAML."""

    def __init__(self, path: Path | None = None) -> None:
        self._profiles: dict[str, NfcProfile] = {}
        if path and path.exists():
            self.load(path)

    @staticmethod
    def normalize_uid(uid: str) -> str:
        clean = uid.strip().upper().replace("-", ":").replace(" ", "")
        return clean

    def load(self, path: Path) -> None:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        profiles = raw.get("profiles", {})
        self._profiles.clear()
        for uid, entry in profiles.items():
            norm = self.normalize_uid(str(uid))
            led_raw = entry.get("led_color")
            led_tuple = None
            if isinstance(led_raw, list) and len(led_raw) == 3:
                led_tuple = (int(led_raw[0]), int(led_raw[1]), int(led_raw[2]))
            self._profiles[norm] = NfcProfile(
                uid=norm,
                name=str(entry.get("name", norm)),
                instruction=str(entry.get("instruction", "")),
                led_color=led_tuple,
                emotion=entry.get("emotion"),
                gesture=entry.get("gesture"),
            )

    def lookup(self, uid: str) -> NfcProfile | None:
        return self._profiles.get(self.normalize_uid(uid))

    def all_profiles(self) -> list[dict]:
        return [
            {
                "uid": p.uid,
                "name": p.name,
                "emotion": p.emotion,
                "gesture": p.gesture,
                "led_color": list(p.led_color) if p.led_color else None,
            }
            for p in self._profiles.values()
        ]
