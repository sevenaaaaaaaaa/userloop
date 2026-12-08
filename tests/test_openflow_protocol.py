"""OpenFlow Platform v3 ForwardAuth + AI Proxy 双向协议测试（UserLoop）."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from userloop.actions.executors import ExecutorContext
from userloop.integrations import ai as ul_ai
from userloop.integrations.openflow_sdk import sign_actor_headers
from userloop.server.app import create_app


def test_forward_auth_bypasses_login_and_blocks_tampered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 启用 auth.json（开启登录门禁）
    (tmp_path / "auth.json").write_text(
        json.dumps([{"username": "admin", "hash": "$2b$12$dummyhash", "role": "admin"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("USERLOOP_PREFIX", "/svc/userloop")
    monkeypatch.setenv("OPENFLOW_BRIDGE_SECRET", "ul_bridge_sec_01")
    app = create_app(data_dir=str(tmp_path))

    with TestClient(app) as client:
        # 匿名调用受保护 API → 401
        r_anon = client.get("/svc/userloop/api/v1/overview")
        assert r_anon.status_code == 401

        # 合法 ForwardAuth 签名头 → 200 放行且注入租户头
        hdrs = sign_actor_headers("admin", "admin:1", "admin", "ul_bridge_sec_01", email="ops@example.com", tenant="default")
        r_ok = client.get("/svc/userloop/api/v1/overview", headers=hdrs)
        assert r_ok.status_code == 200
        assert r_ok.headers.get("X-UserLoop-Tenant") == "main"

        # 篡改角色头 → 401 拒绝
        bad = dict(hdrs)
        bad["X-OpenFlow-Role"] = "superadmin"
        r_bad = client.get("/svc/userloop/api/v1/overview", headers=bad)
        assert r_bad.status_code == 401


@pytest.mark.asyncio
async def test_ai_chat_routes_via_openflow_ai_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "id": "chatcmpl-ul",
            "object": "chat.completion",
            "model": "gpt-4o-mini",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"subject":"Hi","text":"Hello"}'}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })

    monkeypatch.setenv("OPENFLOW_BASE_URL", "http://openflow.local")
    monkeypatch.setenv("OPENFLOW_BRIDGE_SECRET", "ul_ai_tok_99")
    monkeypatch.setenv("OPENFLOW_TENANT", "acme")

    ctx = ExecutorContext(str(tmp_path), {"ai": {"model": "gpt-4o-mini"}})
    res = await ul_ai.chat(
        ctx,
        [{"role": "user", "content": "写一封唤醒邮件 JSON"}],
        transport=httpx.MockTransport(handler),
    )
    assert res["ok"] is True
    assert captured["url"] == "http://openflow.local/api/ai-proxy.php"
    assert captured["headers"].get("authorization") == "Bearer ul_ai_tok_99"
    assert captured["headers"].get("x-openflow-plugin-id") == "userloop-engine"
    assert captured["headers"].get("x-openflow-tenant") == "acme"
