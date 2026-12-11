import asyncio
from pathlib import Path
import pytest

from stackchan_bridge.home_assistant import HomeAssistantClient
from stackchan_bridge.nfc_profiles import NfcProfileStore
from stackchan_bridge.reminders import Reminder, ReminderManager
from stackchan_bridge.tools import ToolExecutor, build_function_declarations


@pytest.mark.asyncio
async def test_tool_executor_hardware_and_reminders():
    sent_commands: list[dict] = []
    triggered: list[Reminder] = []

    async def fake_send(cmd: dict) -> dict:
        sent_commands.append(cmd)
        if cmd.get("type") == "get_head_angles":
            return {"ok": True, "yaw": 12, "pitch": 8}
        return {"ok": True}

    async def on_trigger(rem: Reminder) -> None:
        triggered.append(rem)

    reminders = ReminderManager(on_trigger=on_trigger)
    ha = HomeAssistantClient()
    executor = ToolExecutor(fake_send, reminders, ha)

    res = await executor.execute(
        "set_head_angles", {"yaw": 300, "pitch": -10, "speed": 220}, call_id="c1"
    )
    assert res == {"ok": True, "yaw": 128, "pitch": 0, "speed": 220}
    assert sent_commands[-1]["yaw"] == 128

    head = await executor.execute("get_head_angles", {}, call_id="c2")
    assert head == {"ok": True, "yaw": 12, "pitch": 8}

    led = await executor.execute(
        "set_led_color", {"red": 255, "green": 50, "blue": -5, "effect": "breath"}
    )
    assert led == {"ok": True, "r": 168, "g": 50, "b": 0, "effect": "breath"}

    emo = await executor.execute("set_emotion", {"emotion": "happy", "duration_ms": 2000})
    assert emo["ok"] is True

    bad_emo = await executor.execute("set_emotion", {"emotion": "nonexistent"})
    assert bad_emo["ok"] is False

    rem_res = await executor.execute(
        "create_reminder", {"duration_seconds": 1, "message": "Beber agua"}
    )
    assert rem_res["ok"] is True
    rid = rem_res["reminder"]["id"]
    listed = await executor.execute("list_reminders", {})
    assert len(listed["reminders"]) == 1

    await asyncio.sleep(1.15)
    assert len(triggered) == 1
    assert triggered[0].id == rid
    assert triggered[0].message == "Beber agua"

    reminders.cancel_all()


def test_nfc_profile_store(tmp_path: Path):
    cfg = tmp_path / "nfc.yaml"
    cfg.write_text(
        """
profiles:
  "04:aa:bb:cc":
    name: "Modo Demo"
    led_color: [10, 20, 30]
    emotion: "happy"
    gesture: "nod"
    instruction: "Saluda!"
""",
        encoding="utf-8",
    )
    store = NfcProfileStore(cfg)
    p = store.lookup("04-AA-BB-CC")
    assert p is not None
    assert p.name == "Modo Demo"
    assert p.led_color == (10, 20, 30)
    assert store.lookup("00:00:00:00") is None


def test_function_declarations_cover_all_capabilities():
    names = {d["name"] for d in build_function_declarations(include_home_assistant=True)}
    for required in {
        "set_head_angles",
        "get_head_angles",
        "play_gesture",
        "set_emotion",
        "set_led_color",
        "capture_photo",
        "set_camera_stream",
        "create_reminder",
        "list_reminders",
        "cancel_reminder",
        "get_current_time",
        "control_smart_home",
    }:
        assert required in names
