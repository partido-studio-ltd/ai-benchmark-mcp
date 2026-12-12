"""Public model catalog/pricing adapter. Benchmark scores remain disabled without a verified source."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from typing import Any

from mcp_research_core import MCPServer, envelope, request_json, run_server, source

MODELS = "https://openrouter.ai/api/v1/models"
server = MCPServer(
    "ai-benchmark-mcp",
    version="0.1.0",
    instructions="Search current model metadata and list-price fields. No benchmark results are bundled.",
)


async def _catalog() -> list[dict[str, Any]]:
    payload = await request_json(MODELS, headers={"User-Agent": "Partido-AI-Benchmark-MCP/0.1.0"})
    return payload.get("data", [])


def _valid_id(model_id: str) -> str:
    if not model_id or len(model_id) > 200 or ".." in model_id:
        raise ValueError("invalid model_id")
    return model_id


def _price(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        d = Decimal(str(value))
        return d if d.is_finite() and d >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def _row(m: dict[str, Any]) -> dict[str, Any]:
    architecture = m.get("architecture") or {}
    pricing = m.get("pricing") or {}
    return {
        "model_id": m.get("id"),
        "name": m.get("name"),
        "provider": (m.get("id") or "").split("/", 1)[0],
        "context_window": m.get("context_length"),
        "input_modalities": architecture.get("input_modalities"),
        "output_modalities": architecture.get("output_modalities"),
        "pricing_source_unit": "USD per token as provided by OpenRouter",
        "pricing": {
            k: str(_price(v)) if _price(v) is not None else None for k, v in pricing.items()
        },
        "source_ids": [f"openrouter:{m.get('id')}"],
        "updated_at": m.get("created"),
    }


@server.tool()
async def search_models(
    query: str | None = None,
    provider: str | None = None,
    modality: str | None = None,
    min_context: int | None = None,
    limit: int = 20,
    cursor: int = 0,
) -> dict[str, Any]:
    """Search the OpenRouter public catalog. Cursor is an offset into the freshly retrieved current catalog."""
    if (
        not 1 <= limit <= 50
        or cursor < 0
        or (query and len(query) > 500)
        or (min_context is not None and min_context < 0)
    ):
        raise ValueError("invalid query, limit, cursor, or min_context")
    models = await _catalog()
    q = (query or "").casefold()
    rows = []
    for m in models:
        row = _row(m)
        if q and q not in f"{row['model_id']} {row['name']}".casefold():
            continue
        if provider and provider.casefold() not in str(row["provider"]).casefold():
            continue
        if min_context and (row["context_window"] or 0) < min_context:
            continue
        if modality and modality not in (row["input_modalities"] or []):
            continue
        rows.append(row)
    return envelope(
        rows[cursor : cursor + limit],
        [source("openrouter", MODELS)],
        [
            "Catalog is live at retrieval time; routed catalog model IDs are not base-model identity claims."
        ],
    )


@server.tool()
async def get_model(model_id: str) -> dict[str, Any]:
    """Return current catalog metadata for an exact routed model ID."""
    model_id = _valid_id(model_id)
    model = next((m for m in await _catalog() if m.get("id") == model_id), None)
    if not model:
        return envelope(
            [],
            [source("openrouter", MODELS, model_id)],
            ["No exact model ID found; aliases are not inferred."],
        )
    return envelope(_row(model), [source("openrouter", MODELS, model_id)])


@server.tool()
async def get_model_pricing(
    model_id: str, input_tokens: int | None = None, output_tokens: int | None = None
) -> dict[str, Any]:
    """Return catalog prices and optionally estimate requested token dimensions using Decimal arithmetic; unknown is never free."""
    result = await get_model(model_id)
    if not result["data"]:
        return result
    row = result["data"]
    pricing = row["pricing"]
    for key, val in (("input_tokens", input_tokens), ("output_tokens", output_tokens)):
        if val is not None and (val < 0 or val > 100_000_000):
            raise ValueError(f"{key} must be 0-100000000")
    estimate: dict[str, Any] | None = None
    if input_tokens is not None or output_tokens is not None:
        estimate = {"currency": "USD", "amount": None, "dimensions": {}, "exclusions": []}
        total = Decimal("0")
        known = True
        for dim, tokens, pricekey in (
            ("input", input_tokens, "prompt"),
            ("output", output_tokens, "completion"),
        ):
            if tokens is None:
                continue
            unit_price = _price(pricing.get(pricekey))
            amount = unit_price * tokens if unit_price is not None else None
            estimate["dimensions"][dim] = {
                "tokens": tokens,
                "unit_price_usd_per_token": str(unit_price) if unit_price is not None else None,
                "cost_usd": str(amount) if amount is not None else None,
            }
            if amount is None:
                known = False
            else:
                total += amount
        if known:
            estimate["amount"] = str(total)
        if pricing.get("input_cache_read") is not None:
            estimate["exclusions"].append("cached-input discounts excluded")
    row["estimate"] = estimate
    row["price_as_of"] = result["sources"][0]["retrieved_at"]
    return result


@server.tool()
async def get_benchmark_scores(
    model_id: str, benchmark: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """Benchmark adapter is intentionally unsupported until a licensed, stable, comparable source is verified."""
    _valid_id(model_id)
    if not 1 <= limit <= 50:
        raise ValueError("limit must be 1-50")
    return {
        "schema_version": "1.0",
        "status": "unsupported",
        "data": [],
        "sources": [],
        "warnings": [
            "No benchmark adapter is enabled; no benchmark scores are advertised by this release."
        ],
        "pagination": {"next_cursor": None},
        "meta": {"retrieved_at": None, "truncated": False},
    }


@server.tool()
async def compare_models(
    model_ids: list[str],
    metrics: list[str] | None = None,
    input_tokens: int = 1000,
    output_tokens: int = 1000,
) -> dict[str, Any]:
    """Compare up to ten exact model IDs on catalog context and requested token pricing dimensions."""
    if not 2 <= len(model_ids) <= 10 or input_tokens < 0 or output_tokens < 0:
        raise ValueError("model_ids must contain 2-10 IDs and token counts must be nonnegative")
    rows = []
    warnings = []
    for mid in model_ids:
        result = await get_model_pricing(mid, input_tokens, output_tokens)
        if result["data"]:
            rows.append(result["data"])
        else:
            warnings.append(f"No exact catalog record for {mid}")
    for row in rows:
        row["benchmark_comparability"] = "not available: no verified benchmark adapter"
    return envelope(rows, [source("openrouter", MODELS)], warnings)


@server.tool()
async def find_models_for_task(
    task: str,
    max_input_price: str | None = None,
    min_context: int | None = None,
    required_modalities: list[str] | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Filter by explicit catalog capabilities, context, and input price; known task terms map only to listed input modalities."""
    if not task.strip() or len(task) > 500 or not 1 <= limit <= 50:
        raise ValueError("task must be 1-500 chars and limit 1-50")
    cap = _price(max_input_price)
    if max_input_price is not None and cap is None:
        raise ValueError("max_input_price must be a nonnegative decimal USD/token value")
    rows = [
        _row(m)
        for m in await _catalog()
        if not min_context or (m.get("context_length") or 0) >= min_context
    ]
    wanted = set(required_modalities or [])
    task_key = task.casefold()
    task_map = {
        "vision": {"image"},
        "image": {"image"},
        "photo": {"image"},
        "audio": {"audio"},
        "speech": {"audio"},
        "voice": {"audio"},
    }
    mapped = next((value for term, value in task_map.items() if term in task_key), set())
    wanted.update(mapped)
    data = []
    for r in rows:
        if wanted and not wanted.issubset(set(r["input_modalities"] or [])):
            continue
        price = _price(r["pricing"].get("prompt"))
        if cap is not None and (price is None or price > cap):
            continue
        data.append(
            {
                **r,
                "selection_reason": "meets supplied catalog constraints",
                "task_capability_assessed": bool(mapped),
            }
        )
    warnings = [
        "No subjective 'best model' ranking is performed; model quality for the task is unmeasured."
    ]
    if not mapped:
        warnings.append(
            "No catalog capability mapping exists for this task; only explicit constraints were applied."
        )
    return envelope(data[:limit], [source("openrouter", MODELS)], warnings)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Benchmark MCP")
    parser.add_argument("--version", action="version", version="0.1.0")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    run_server(
        server, transport=args.transport, host=args.host, port=args.port, log_level=args.log_level
    )


if __name__ == "__main__":
    main()
