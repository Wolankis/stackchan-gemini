from __future__ import annotations

from typing import Any
import httpx


class HomeAssistantClient:
    """Optional Home Assistant REST API + custom webhook connector."""

    def __init__(
        self, ha_url: str = "", ha_token: str = "", webhook_url: str = ""
    ) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token.strip()
        self.webhook_url = webhook_url.strip()

    @property
    def is_ha_configured(self) -> bool:
        return bool(self.ha_url and self.ha_token)

    @property
    def is_webhook_configured(self) -> bool:
        return bool(self.webhook_url)

    async def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str | None = None,
        service_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.is_ha_configured:
            return {
                "ok": False,
                "error": "Home Assistant no está configurado (define HA_URL y HA_TOKEN en .env).",
            }

        payload: dict[str, Any] = dict(service_data or {})
        if entity_id:
            payload["entity_id"] = entity_id

        url = f"{self.ha_url}/api/services/{domain}/{service}"
        headers = {
            "Authorization": f"Bearer {self.ha_token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "status": resp.status_code,
                    "error": resp.text[:300],
                }
            return {"ok": True, "status": resp.status_code, "service": f"{domain}.{service}"}

    async def get_entity_state(self, entity_id: str) -> dict[str, Any]:
        if not self.is_ha_configured:
            return {
                "ok": False,
                "error": "Home Assistant no está configurado (define HA_URL y HA_TOKEN en .env).",
            }

        url = f"{self.ha_url}/api/states/{entity_id}"
        headers = {"Authorization": f"Bearer {self.ha_token}"}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                return {"ok": False, "status": resp.status_code, "error": resp.text[:300]}
            data = resp.json()
            return {
                "ok": True,
                "entity_id": data.get("entity_id", entity_id),
                "state": data.get("state"),
                "attributes": data.get("attributes", {}),
            }

    async def trigger_webhook(
        self, event_name: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not self.is_webhook_configured:
            return {
                "ok": False,
                "error": "No hay CUSTOM_WEBHOOK_URL configurado en .env.",
            }

        body = {"event": event_name, "payload": payload or {}}
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(self.webhook_url, json=body)
            return {
                "ok": resp.status_code < 400,
                "status": resp.status_code,
                "response": resp.text[:300],
            }
