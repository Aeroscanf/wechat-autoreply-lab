from __future__ import annotations

from fastapi.testclient import TestClient

from wechat_autoreply.application.console_service import ConsoleService
from wechat_autoreply.web import create_app


class MemoryCredentials:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, reference: str) -> str | None:
        return self.values.get(reference)

    def set(self, reference: str, secret: str) -> None:
        self.values[reference] = secret

    def is_available(self, reference: str) -> bool:
        return reference in self.values


def test_console_api_manages_configuration_and_simulates_without_sending(tmp_path) -> None:
    credentials = MemoryCredentials()
    service = ConsoleService(
        database_path=tmp_path / "console.db",
        control_path=tmp_path / "control.json",
        credential_store=credentials,
    )
    app = create_app(service)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/status").json()["runner"]["running"] is False

        whitelist = client.put("/api/whitelist", json={"conversations": ["测试联系人"]})
        assert whitelist.status_code == 200
        assert whitelist.json()["conversations"] == ["测试联系人"]

        rule = client.post(
            "/api/rules",
            json={
                "name": "greeting",
                "priority": 10,
                "keywords": ["你好"],
                "conversation_ids": ["测试联系人"],
                "reply_text": "你好，已收到。",
            },
        )
        assert rule.status_code == 200

        simulated = client.post(
            "/api/simulate",
            json={"conversation": "测试联系人", "text": "你好"},
        )
        assert simulated.status_code == 200
        assert simulated.json() == {
            "action": "reply",
            "reason": "rule_matched",
            "matched_rule": "greeting",
            "reply_text": "你好，已收到。",
            "sent": False,
            "mode": "simulation",
        }

        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["database"] is True


def test_console_model_secret_uses_credential_store_and_is_not_returned(tmp_path) -> None:
    credentials = MemoryCredentials()
    service = ConsoleService(
        database_path=tmp_path / "console.db",
        control_path=tmp_path / "control.json",
        credential_store=credentials,
    )

    with TestClient(create_app(service)) as client:
        response = client.put(
            "/api/model",
            json={
                "enabled": True,
                "provider": "custom",
                "base_url": "https://example.test/v1",
                "model": "test-model",
                "credential_name": "default",
                "api_key": "top-secret",
            },
        )

        assert response.status_code == 200
        assert credentials.values == {"default": "top-secret"}
        assert "top-secret" not in response.text
        assert client.get("/api/configuration").json()["model"]["credential_available"] is True


def test_console_rejects_non_object_payload(tmp_path) -> None:
    service = ConsoleService(
        database_path=tmp_path / "console.db",
        control_path=tmp_path / "control.json",
        credential_store=MemoryCredentials(),
    )

    with TestClient(create_app(service)) as client:
        response = client.put("/api/runtime", json=[])

    assert response.status_code == 400
    assert response.json()["detail"] == "request body must be an object"
