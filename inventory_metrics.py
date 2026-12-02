"""Pure inventory report metrics, deliberately based on part numbers not min/maintaining quantities."""
from __future__ import annotations
from typing import Iterable, Mapping, Any
from decimal import Decimal


def stock_availability_metrics(parts: Iterable[Mapping[str, Any]]) -> dict[str, int | float | None]:
    """Count each active part record as available (1) when on-hand > 0, else 0.

    A quantity of 2 with maintaining quantity 4 counts as one available part.
    A quantity of 0 with maintaining quantity 2 counts as one zero-stock part.
    Maintaining quantity is not an input to this metric by design.
    """
    rows = list(parts)
    total = len(rows)
    available = sum(1 for part in rows if int(part.get("qty_on_hand", 0) or 0) > 0)
    zero = total - available
    percentage = (available * 100.0 / total) if total else None
    return {
        "part_numbers": total,
        "available_part_numbers": available,
        "zero_stock_part_numbers": zero,
        "availability_percent": percentage,
    }


def inventory_value_by_currency(parts: Iterable[Mapping[str, Any]]) -> dict[str, Decimal]:
    """Return stock value totals separated by the part's recorded currency.

    No foreign-exchange conversion is performed. This prevents USD/JPY values
    from being silently added to PHP values as if they were the same currency.
    """
    totals: dict[str, Decimal] = {}
    for part in parts:
        currency = str(part.get("unit_cost_currency") or "PHP").strip().upper() or "PHP"
        unit_cost = Decimal(str(part.get("unit_cost") or 0))
        qty_on_hand = Decimal(str(part.get("qty_on_hand") or 0))
        totals[currency] = totals.get(currency, Decimal("0")) + unit_cost * qty_on_hand
    return dict(sorted(totals.items()))


def format_inventory_value_by_currency(values: Mapping[str, Any] | Iterable[Mapping[str, Any]]) -> str:
    """Format currency subtotals without implying an exchange-rate conversion."""
    if isinstance(values, Mapping):
        totals = {str(k).upper(): Decimal(str(v or 0)) for k, v in values.items()}
    else:
        totals = inventory_value_by_currency(values)
    if not totals:
        return "PHP 0.00"
    return " | ".join(f"{currency} {amount:,.2f}" for currency, amount in sorted(totals.items()))
