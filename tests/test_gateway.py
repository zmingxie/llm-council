import asyncio
import json

import httpx
import pytest

from backend import gateway

MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture
def fake_gateway(monkeypatch):
    """Answer gateway requests with the given response and record them."""
    def install(response):
        seen = []

        def handler(request):
            seen.append(request)
            return response

        real_client = httpx.AsyncClient
        monkeypatch.setattr(gateway.httpx, "AsyncClient",
                            lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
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
