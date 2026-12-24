"""Netlify AI Gateway client for making LLM requests."""

import httpx
from typing import List, Dict, Any, Optional
from .config import GATEWAY_API_KEY, GATEWAY_BASE_URL


class GatewayAuthError(Exception):
    """The gateway answered 401, usually because the key expired."""


async def query_model(
    model: str,
    messages: List[Dict[str, str]],
    timeout: float = 120.0
) -> Optional[Dict[str, Any]]:
    """
    Query a single model via Netlify AI Gateway.

    Args:
        model: Gateway model name (e.g., "gpt-6.3-astra")
        messages: List of message dicts with 'role' and 'content'
        timeout: Request timeout in seconds

    Returns:
        Response dict with 'content' and optional 'reasoning_details', or None if failed

    Raises:
        GatewayAuthError: The key is expired or invalid
    """
    headers = {
        "Authorization": f"Bearer {GATEWAY_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "messages": messages,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{GATEWAY_BASE_URL}/v1/chat/completions",
                headers=headers,
                json=payload
            )
            if response.status_code == 401:
                raise GatewayAuthError(
                    f"Netlify AI Gateway rejected the request for {model} (401). Its key expires after two "
                    "hours. Restart the app with `netlify dev:exec ./start.sh`, then ask again in a new "
                    "conversation. If a restart does not help, the problem is with that model."
                )
            response.raise_for_status()

            data = response.json()
            message = data['choices'][0]['message']

            return {
                'content': message.get('content'),
                'reasoning_details': message.get('reasoning_details')
            }

    except GatewayAuthError as e:
        print(f"Error querying model {model}: {e}")
        raise
    except Exception as e:
        print(f"Error querying model {model}: {e}")
        return None


async def query_models_parallel(
    models: List[str],
    messages: List[Dict[str, str]]
) -> Dict[str, Optional[Dict[str, Any]]]:
    """
    Query multiple models in parallel.

    Args:
        models: List of gateway model names
        messages: List of message dicts to send to each model

    Returns:
        Dict mapping model identifier to response dict (or None if failed)

    Raises:
        GatewayAuthError: The gateway rejected the key for every model
    """
    import asyncio

    # Create tasks for all models
    tasks = [query_model(model, messages) for model in models]

    # Wait for all to complete
    responses = await asyncio.gather(*tasks, return_exceptions=True)

    # One rejected model may be a provider problem. All of them means a bad key.
    rejected = [r for r in responses if isinstance(r, GatewayAuthError)]
    if rejected and len(rejected) == len(responses):
        raise rejected[0]
    responses = [None if isinstance(r, GatewayAuthError) else r for r in responses]

    # Map models to their responses
    return {model: response for model, response in zip(models, responses)}
