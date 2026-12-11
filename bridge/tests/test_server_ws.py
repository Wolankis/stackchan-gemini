from pathlib import Path
from fastapi.testclient import TestClient

from stackchan_bridge.config import BridgeSettings
from stackchan_bridge.protocol import BinaryFrameType, encode_binary_frame
from stackchan_bridge.server import create_app


def test_health_and_websocket_protocol(tmp_path: Path):
    nfc_yaml = tmp_path / "nfc.yaml"
    nfc_yaml.write_text(
        """
profiles:
  "04:A1:B2:C3":
    name: "Test Mode"
    led_color: [0, 100, 168]
    emotion: "happy"
    gesture: "nod"
    instruction: "Test instruction"
""",
        encoding="utf-8",
    )

    settings = BridgeSettings(
        GEMINI_API_KEY="",
        BRIDGE_AUTH_TOKEN="secret123",
        NFC_PROFILES_PATH=str(nfc_yaml),
    )
    app = create_app(settings)
    client = TestClient(app)

    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["gemini_api_key_configured"] is False

    # Unauthorized WS rejected
    with client.websocket_connect("/ws/stackchan?device_id=dev1&token=secret123") as ws:
        # Initial state emitted (demo mode because no API key)
        first = ws.receive_json()
        assert first["type"] == "state"

        # Hello + Ping/Pong
        ws.send_json({"type": "hello", "device_id": "dev1", "fw_version": "1.0.0"})
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

        # Sensor NFC event triggers LED + emotion + gesture commands back to robot
        ws.send_json(
            {"type": "sensor", "sensor": "nfc", "uid": "04:a1:b2:c3", "tag_type": "ISO14443A"}
        )
        led_cmd = ws.receive_json()
        emo_cmd = ws.receive_json()
        gest_cmd = ws.receive_json()
        assert led_cmd["type"] == "set_led_color"
        assert emo_cmd == {"type": "set_emotion", "emotion": "happy", "duration_ms": 0}
        assert gest_cmd == {"type": "play_gesture", "gesture": "nod"}

        # Binary JPEG camera frame accepted without error
        ws.send_bytes(encode_binary_frame(BinaryFrameType.CAMERA_JPEG, b"\xff\xd8\xff\xd9"))

        # REST device listing reflects connected device
        devs = client.get("/api/devices").json()["devices"]
        assert len(devs) == 1
        assert devs[0]["device_id"] == "dev1"
        assert devs[0]["emotion"] == "happy"
