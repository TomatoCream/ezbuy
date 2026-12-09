"""ezbuy.sg client library and CLI.

Library use::

    from ezbuy import EzbuyClient, DeclaredItem, Session

    with EzbuyClient(Session.load().cookies) as ez:
        order = ez.find_order("SG11700000000001")
        ez.declare(order.id, [
            DeclaredItem(ez.find_category("Foundation"), qty=1, unit_value=500),  # S$5.00
        ])
"""

from __future__ import annotations

from .client import AuthError, EzbuyClient, EzbuyError
from .models import Category, DeclaredItem, Order, cents_to_dollars, dollars_to_cents
from .session import Session

__all__ = [
    "AuthError",
    "Category",
    "DeclaredItem",
    "EzbuyClient",
    "EzbuyError",
    "Order",
    "Session",
    "cents_to_dollars",
    "dollars_to_cents",
    "main",
]


def main() -> None:
    from .cli import main as _main

    _main()
