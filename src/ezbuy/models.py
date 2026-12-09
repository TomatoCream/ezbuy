"""Typed views over ezbuy API payloads.

Money values on the wire are integer cents serialised as strings
(``"500"`` == S$5.00). These models keep cents as ``int`` and convert at the edges.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any


def dollars_to_cents(value: str | float | Decimal) -> int:
    """Parse a dollar amount (``"5"``, ``"5.00"``, ``"$12.5"``) into integer cents."""
    text = str(value).strip().lstrip("$").replace(",", "")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"not a price: {value!r}") from exc
    if amount < 0:
        raise ValueError(f"price must not be negative: {value!r}")
    return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def cents_to_dollars(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


@dataclass(frozen=True, slots=True)
class Category:
    """A declarable item category (the leaf ``subCategories`` of the tree)."""

    id: str
    name: str
    declared_min: int = 0  # cents
    is_default: bool = False
    parent: str = ""

    @classmethod
    def from_api(cls, raw: dict[str, Any], parent: str = "") -> Category:
        return cls(
            id=str(raw["id"]),
            name=raw.get("name", ""),
            declared_min=int(raw.get("declaredMin") or 0),
            is_default=bool(raw.get("isDefault", False)),
            parent=parent,
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "isDefault": self.is_default,
            "declaredMin": str(self.declared_min),
        }


@dataclass(slots=True)
class DeclaredItem:
    """One line of an order's customs declaration.

    ``unit_value`` is the declared value of ONE unit, in cents; the order's
    declared total is ``sum(qty * unit_value)``.
    """

    category: Category
    qty: int
    unit_value: int
    product_name: str = ""

    def __post_init__(self) -> None:
        if self.qty < 1:
            raise ValueError(f"qty must be >= 1, got {self.qty}")
        if self.unit_value < 0:
            raise ValueError("declared value must not be negative")

    @property
    def total(self) -> int:
        return self.qty * self.unit_value

    @property
    def below_minimum(self) -> bool:
        return self.unit_value < self.category.declared_min

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> DeclaredItem:
        return cls(
            category=Category.from_api(raw["category"]),
            qty=int(raw.get("qty") or 1),
            unit_value=int(raw.get("declaredValue") or 0),
            product_name=raw.get("productName", ""),
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "productName": self.product_name,
            "qty": self.qty,
            "category": self.category.to_api(),
            "declaredValue": str(self.unit_value),
        }


@dataclass(slots=True)
class Order:
    """A ship-for-me parcel sitting in an overseas warehouse."""

    id: str
    order_number: str
    warehouse_id: str = ""
    warehouse_name: str = ""
    carrier: str = ""
    tracking_no: str = ""
    status: str = ""
    created: int = 0
    declared_value: int = 0  # cents, order total
    items: list[DeclaredItem] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_declared(self) -> bool:
        return bool(self.items)

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> Order:
        warehouse = raw.get("warehouse") or {}
        carrier = raw.get("carrierCompany") or {}
        return cls(
            id=str(raw["id"]),
            order_number=raw.get("orderNumber", ""),
            warehouse_id=warehouse.get("id", ""),
            warehouse_name=warehouse.get("name", ""),
            carrier=carrier.get("name", ""),
            tracking_no=carrier.get("trackingNo", ""),
            status=raw.get("statusDescriptive") or raw.get("status", ""),
            created=int(raw.get("createdDate") or 0),
            declared_value=int(raw.get("declaredValue") or 0),
            items=[DeclaredItem.from_api(i) for i in raw.get("items") or []],
            raw=raw,
        )

    def matches(self, ref: str) -> bool:
        """True if ``ref`` is this order's id, order number, or tracking number."""
        ref = ref.strip()
        return ref.casefold() in {
            self.id.casefold(),
            self.order_number.casefold(),
            self.tracking_no.casefold(),
        } - {""}


# ------------------------------------------------------------- shipping

# friendly aliases → ezbuy methodCode
SHIPPING_ALIASES = {
    "sea": "OceanShipping",
    "air": "EconomicAir",
    "economy": "EconomicAir",
    "sensitive": "UrgentAirExpress",
}


@dataclass(slots=True)
class DeliveryAddress:
    """Where the shipment is delivered in Singapore: a pickup station or home."""

    id: str
    kind: str  # deliveryMethodCode: "NeighbourhoodStation", "Home", …
    name: str
    address: str
    recipient: str
    phone: str
    fee: str = ""
    unavailable: str = ""  # reason, empty if usable
    recommended: bool = False

    @classmethod
    def from_station(cls, raw: dict[str, Any], recommended: bool = False) -> DeliveryAddress:
        return cls(
            id=str(raw["id"]),
            kind=raw.get("deliveryMethodCode") or "NeighbourhoodStation",
            name=raw.get("stationName", ""),
            address=raw.get("stationAddress") or raw.get("stationName", ""),
            recipient=raw.get("shipToName", ""),
            phone=raw.get("shipToPhone", ""),
            fee=raw.get("deliveryFee", ""),
            unavailable=(raw.get("unavailableReason") or "unavailable") if raw.get("isUnavailable") else "",
            recommended=recommended,
        )

    @classmethod
    def from_home(cls, raw: dict[str, Any]) -> DeliveryAddress:
        return cls(
            id=str(raw["id"]),
            kind=raw.get("deliveryMethodCode") or "Home",
            name="Home",
            address=raw.get("address", ""),
            recipient=raw.get("userName", ""),
            phone=raw.get("telephone", ""),
            fee=raw.get("deliveryFee", ""),
            unavailable=(raw.get("unavailableReason") or "unavailable") if raw.get("isUnavailable") else "",
        )

    def to_delivery_info(self) -> dict[str, Any]:
        return {
            "deliveryMethodId": self.id,
            "deliveryMethodCode": self.kind,
            "deliveryMethodName": self.kind,
            "address": self.address,
            "recipient": self.recipient,
            "phone": self.phone,
            "pickupPeriodId": "0",
            "deliveryFee": "",
            "isRecommend": False,
            "deliveryTime": "",
        }


@dataclass(slots=True)
class ShipmentQuote:
    """Result of ``ReckonFee``: the fees ezbuy will bill for a shipment."""

    order_ids: list[str]
    fees: list[tuple[str, str]]  # (title, "$4.50")
    total_fee: int  # cents
    total_weight: int  # grams
    method: dict[str, Any]
    address: DeliveryAddress
    checkout_info: dict[str, Any]  # exactly what SubmitShipmentOrders needs


@dataclass(slots=True)
class Bill:
    bill_id: str
    bill_type: str
    total_fee: int  # cents


# ------------------------------------------------------- incoming parcels

# ezbuy courier id → English aliases (names on the wire are Chinese)
COURIER_ALIASES: dict[str, tuple[str, ...]] = {
    "31": ("sf", "sf express", "shunfeng"),
    "32": ("sto", "shentong"),
    "33": ("yto", "yuantong"),
    "34": ("zto", "zhongtong"),
    "35": ("jt", "j&t", "jitu"),
    "36": ("yunda", "yd"),
    "38": ("ems", "china post", "youzheng"),
    "44": ("deppon", "debang"),
    "61": ("jd", "jd logistics", "jingdong"),
    "63": ("wanxiang",),
    "65": ("danniao",),
    "39": ("other",),
}

# tracking-number prefix → alias (best effort; pure-digit numbers are ambiguous)
_TRACKING_PREFIXES = (("SF", "sf"), ("YT", "yto"), ("JT", "jt"), ("JD", "jd"), ("DPK", "deppon"), ("DD", "danniao"))


def guess_courier(tracking_no: str) -> str | None:
    t = tracking_no.strip().upper()
    for prefix, alias in _TRACKING_PREFIXES:
        if t.startswith(prefix) and t[len(prefix):len(prefix) + 1].isdigit():
            return alias
    return None


@dataclass(frozen=True, slots=True)
class Warehouse:
    id: str
    name: str
    supports_add: bool = True

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> Warehouse:
        return cls(raw["id"], raw.get("name", ""), bool(raw.get("isSuportAddItem", True)))

    def to_api(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "isSuportAddItem": self.supports_add}


@dataclass(frozen=True, slots=True)
class Courier:
    id: str
    name: str

    @property
    def aliases(self) -> tuple[str, ...]:
        return COURIER_ALIASES.get(self.id, ())

    @property
    def label(self) -> str:
        return f"{self.name} ({self.aliases[0].upper()})" if self.aliases else self.name

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> Courier:
        return cls(str(raw["id"]), raw.get("name", ""))


@dataclass(slots=True)
class WarehouseInfo:
    couriers: list[Courier]
    services: list[dict[str, Any]]  # e.g. AddedServiceTypePhoto, $1/parcel
    categories: list[Category]
