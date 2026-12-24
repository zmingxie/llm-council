import asyncio
import json

import httpx

from backend import gateway


def test_query_model_posts_openai_format_to_the_gateway(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(gateway.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(gateway, "GATEWAY_BASE_URL", "https://example.test/.netlify/ai")
    monkeypatch.setattr(gateway, "GATEWAY_API_KEY", "gateway-key")

    messages = [{"role": "user", "content": "Hi"}]
    result = asyncio.run(gateway.query_model("claude-opus-5-6", messages))

    assert result["content"] == "OK"
    assert str(seen[0].url) == "https://example.test/.netlify/ai/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer gateway-key"
    assert json.loads(seen[0].content) == {"model": "claude-opus-5-6", "messages": messages}
