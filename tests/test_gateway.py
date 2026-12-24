import asyncio
import json

import httpx
import pytest

from backend import council, gateway, main, storage

REAL_CLIENT = httpx.AsyncClient  # fake_gateway patches httpx.AsyncClient
MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture
def fake_gateway(monkeypatch):
    """Answer gateway requests with a response, or a function of the request, and record them."""
    def install(response):
        seen = []

        def handler(request):
            seen.append(request)
            return response(request) if callable(response) else response

        monkeypatch.setattr(gateway.httpx, "AsyncClient",
                            lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
        monkeypatch.setattr(gateway, "GATEWAY_BASE_URL", "https://example.test/.netlify/ai")
        monkeypatch.setattr(gateway, "GATEWAY_API_KEY", "gateway-key")
        return seen
    return install


def test_query_model_posts_openai_format_to_the_gateway(fake_gateway):
    seen = fake_gateway(httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]}))

    result = asyncio.run(gateway.query_model("claude-opus-5-6", MESSAGES))

    assert result["content"] == "OK"
    assert str(seen[0].url) == "https://example.test/.netlify/ai/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer gateway-key"
    assert json.loads(seen[0].content) == {"model": "claude-opus-5-6", "messages": MESSAGES}


def test_rejected_key_raises_instead_of_dropping_every_model(fake_gateway):
    fake_gateway(httpx.Response(401))
    with pytest.raises(gateway.GatewayAuthError, match="Restart the app"):
        asyncio.run(gateway.query_models_parallel(["gpt-6.3-astra", "claude-opus-5-6"], MESSAGES))


def test_other_failures_still_drop_only_that_model(fake_gateway):
    fake_gateway(httpx.Response(500))
    assert asyncio.run(gateway.query_model("gpt-6.3-astra", MESSAGES)) is None


OK = {"choices": [{"message": {"role": "assistant", "content": "FINAL RANKING:\n1. Response A"}}]}


def test_one_rejected_model_does_not_stop_the_others(fake_gateway):
    fake_gateway(lambda r: httpx.Response(401) if json.loads(r.content)["model"] == "grok-4.7"
                 else httpx.Response(200, json=OK))
    result = asyncio.run(gateway.query_models_parallel(["gpt-6.3-astra", "grok-4.7"], MESSAGES))
    assert result["grok-4.7"] is None
    assert result["gpt-6.3-astra"]["content"].startswith("FINAL RANKING")


def _post(path):
    async def call():
        async with REAL_CLIENT(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            conversation = (await client.post("/api/conversations", json={})).json()["id"]
            return conversation, await client.post(f"/api/conversations/{conversation}/{path}", json={"content": "Q?"})
    return asyncio.run(call())


def test_key_that_expires_after_stage_1_keeps_the_answers(fake_gateway, monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DATA_DIR", str(tmp_path))
    first_prompt_only = lambda r: (httpx.Response(200, json=OK)
                                   if json.loads(r.content)["messages"][0]["content"] == "Q?"
                                   else httpx.Response(401))
    fake_gateway(first_prompt_only)

    conversation, response = _post("message/stream")

    assert '"type": "complete"' in response.text
    saved = storage.get_conversation(conversation)
    answer = saved["messages"][-1]
    assert [a["model"] for a in answer["stage1"]] == council.COUNCIL_MODELS
    assert "Restart the app" in answer["stage3"]["response"]
    assert saved["title"] == "New Conversation"


@pytest.mark.parametrize("path, status", [("message", 502), ("message/stream", 200)])
def test_rejected_key_is_reported_saved_and_logged(fake_gateway, monkeypatch, tmp_path, capsys, path, status):
    monkeypatch.setattr(storage, "DATA_DIR", str(tmp_path))
    fake_gateway(httpx.Response(401))

    conversation, response = _post(path)

    assert response.status_code == status
    assert "Restart the app" in response.text
    saved = storage.get_conversation(conversation)["messages"]
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert "Restart the app" in saved[-1]["stage3"]["response"]
    log = capsys.readouterr().out
    assert all(f"Error querying model {m}" in log for m in council.COUNCIL_MODELS)
