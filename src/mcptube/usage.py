"""Token usage and cost of the LLM calls made by MCPTube."""

from __future__ import annotations

import functools
import logging
import sqlite3
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import litellm

from mcptube.config import settings
from mcptube.storage.connection import PrivateDatabase

logger = logging.getLogger(__name__)

_operation: ContextVar[str] = ContextVar("llm_operation", default="other")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    operation TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    cached_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost REAL
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON llm_usage(created_at);
"""

# Calls without a stored cost use the prices configured now, if any.
_COST = (
    "COALESCE(cost, ((input_tokens - cached_tokens) * :input_price "
    "+ cached_tokens * :cached_price + output_tokens * :output_price) / 1000000.0)"
)
_TOTALS = (
    "COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
    "COALESCE(SUM(cached_tokens), 0) AS cached_tokens, "
    "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
    f"SUM({_COST}) AS cost, COALESCE(SUM({_COST} IS NULL), 0) AS unpriced_calls"
)


def tracked(operation: str) -> Callable:
    """Attribute the LLM calls made inside the decorated function to an operation."""

    def decorator(function: Callable) -> Callable:
        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            token = _operation.set(operation)
            try:
                return function(*args, **kwargs)
            finally:
                _operation.reset(token)

        return wrapper

    return decorator


def configured_prices() -> dict[str, float | None]:
    """Prices per million tokens set by the user; None unless input and output are set."""
    price_in, price_out = settings.llm_price_input, settings.llm_price_output
    if price_in is None or price_out is None:
        return {"input_price": None, "cached_price": None, "output_price": None}
    cached = settings.llm_price_cached_input
    return {
        "input_price": price_in,
        "cached_price": price_in if cached is None else cached,
        "output_price": price_out,
    }


def _tokens(source: Any, name: str) -> int:
    value = getattr(source, name, None)
    return max(value, 0) if isinstance(value, int) else 0


def _known_cost(response: Any) -> float | None:
    """Cost stated by the provider or, failing that, from LiteLLM's public price list."""
    stated = getattr(getattr(response, "usage", None), "cost", None)
    if isinstance(stated, int | float) and stated > 0:
        return float(stated)
    if configured_prices()["input_price"] is not None:
        return None  # The report applies the configured prices.
    try:
        listed = litellm.completion_cost(completion_response=response)
    except Exception:  # noqa: BLE001 - LiteLLM raises bare exceptions for unknown models
        return None
    # LiteLLM reports 0 for models it has no price for.
    return listed if isinstance(listed, int | float) and listed > 0 else None


def _estimated_tokens(request: dict[str, Any], response: Any) -> tuple[int, int]:
    """Count the tokens locally, for providers that do not report them."""
    answer = response.choices[0].message.content
    if not isinstance(answer, str):
        return 0, 0
    model = request["model"]
    return (
        litellm.token_counter(model=model, messages=request["messages"]),
        litellm.token_counter(model=model, text=answer),
    )


class UsageStore:
    """Persists one row per LLM call and aggregates them for the report."""

    def __init__(self, db_path: str | Path) -> None:
        self._db = PrivateDatabase(db_path, _SCHEMA)

    def add(
        self,
        *,
        operation: str,
        model: str,
        input_tokens: int,
        cached_tokens: int,
        output_tokens: int,
        cost: float | None = None,
        created_at: datetime | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO llm_usage (created_at, operation, model, input_tokens, "
                "cached_tokens, output_tokens, cost) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (created_at or datetime.now(UTC)).isoformat(),
                    operation,
                    model,
                    input_tokens,
                    min(cached_tokens, input_tokens),
                    output_tokens,
                    cost,
                ),
            )

    def report(self, days: int, utc_offset_minutes: int = 0) -> dict[str, Any]:
        """Aggregate the last days, including today, by period, operation and model.

        Periods are calendar days in the given UTC offset, or months beyond 92 days.
        """
        offset = timedelta(minutes=utc_offset_minutes)
        today = (datetime.now(UTC) + offset).date()
        monthly = days > 92
        first = today - timedelta(days=days - 1)
        if monthly:
            first = first.replace(day=1)
        start = datetime(first.year, first.month, first.day, tzinfo=UTC) - offset
        params = {
            "start": start.isoformat(),
            "offset": f"{utc_offset_minutes} minutes",
            "format": "%Y-%m" if monthly else "%Y-%m-%d",
            **configured_prices(),
        }
        where = "FROM llm_usage WHERE created_at >= :start"

        def grouped(conn: sqlite3.Connection, key: str, order: str) -> list[dict[str, Any]]:
            sql = f"SELECT {key} AS name, {_TOTALS} {where} GROUP BY 1 ORDER BY {order}"
            return [dict(row) for row in conn.execute(sql, params)]

        with self._db.transaction() as conn:
            totals = dict(conn.execute(f"SELECT {_TOTALS} {where}", params).fetchone())
            by_size = "cost DESC, input_tokens + output_tokens DESC"
            used = {
                row["name"]: row
                for row in grouped(conn, "strftime(:format, created_at, :offset)", "1")
            }
            operations = grouped(conn, "operation", by_size)
            models = grouped(conn, "model", by_size)
            recorded_since = conn.execute("SELECT MIN(created_at) FROM llm_usage").fetchone()[0]

        names = []
        day = first
        while day <= today:
            name = day.strftime(params["format"])
            if not names or names[-1] != name:
                names.append(name)
            day += timedelta(days=1)
        empty = {
            "calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0,
            "cost": None, "unpriced_calls": 0,
        }
        return {
            "days": days,
            "unit": "month" if monthly else "day",
            "totals": totals,
            "periods": [used.get(name, {"name": name, **empty}) for name in names],
            "operations": operations,
            "models": models,
            "recorded_since": recorded_since,
        }


_stores: dict[Path, UsageStore] = {}


def get_usage_store() -> UsageStore:
    """Return the store of the configured data directory."""
    path = settings.data_dir / "usage.db"
    return _stores.setdefault(path, UsageStore(path))


def completion(**kwargs: Any) -> Any:
    """Call the LLM through LiteLLM and record the tokens it used."""
    response = litellm.completion(**kwargs)
    try:
        usage = getattr(response, "usage", None)
        details = getattr(usage, "prompt_tokens_details", None)
        input_tokens = _tokens(usage, "prompt_tokens")
        output_tokens = _tokens(usage, "completion_tokens")
        if not input_tokens and not output_tokens:
            input_tokens, output_tokens = _estimated_tokens(kwargs, response)
        if input_tokens or output_tokens:
            get_usage_store().add(
                operation=_operation.get(),
                model=str(kwargs["model"]),
                input_tokens=input_tokens,
                cached_tokens=_tokens(details, "cached_tokens"),
                output_tokens=output_tokens,
                cost=_known_cost(response),
            )
    except Exception:
        # Accounting must never lose an answer that has already been paid for.
        logger.exception("Could not record LLM usage")
    return response
