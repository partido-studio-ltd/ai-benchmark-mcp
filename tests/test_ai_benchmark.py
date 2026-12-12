from decimal import Decimal

import pytest
import respx
from ai_benchmark_mcp.server import _price, get_benchmark_scores, search_models, server
from httpx import Response


def test_price_uses_exact_decimal_and_unknown_stays_unknown():
    assert _price("0.0000002") == Decimal("0.0000002")
    assert _price(None) is None


@pytest.mark.asyncio
async def test_benchmark_capability_stays_unsupported():
    result = await get_benchmark_scores("vendor/model")
    assert result["status"] == "unsupported"
    assert result["data"] == []


@pytest.mark.asyncio
async def test_catalog_search_preserves_unknown_price_as_null():
    fixture = {
        "data": [
            {
                "id": "vendor/model-1",
                "name": "Example",
                "context_length": 32000,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "pricing": {"prompt": "0.000001", "completion": None},
            }
        ]
    }
    with respx.mock() as router:
        router.get("https://openrouter.ai/api/v1/models").mock(
            return_value=Response(200, json=fixture)
        )
        result = await search_models("Example")
    assert result["data"][0]["model_id"] == "vendor/model-1"
    assert result["data"][0]["pricing"]["completion"] is None


@pytest.mark.asyncio
async def test_server_registers_tools():
    try:
        from mcp import Client
    except ImportError:
        names = {t.name for t in await server.list_tools()}
    else:
        async with Client(server) as client:
            names = {t.name for t in (await client.list_tools()).tools}
    assert {
        "search_models",
        "get_model",
        "get_model_pricing",
        "get_benchmark_scores",
        "compare_models",
        "find_models_for_task",
    } <= names
