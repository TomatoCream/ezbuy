"""HTTP client for the ezbuy.sg web API (the JSON-RPC-ish ``/api/<service>/<Method>``).

Every call is a ``POST`` whose body is a raw JSON document sent with a
``application/x-www-form-urlencoded`` content type — this mirrors the web
frontend exactly. Authentication is cookie based; the server sets the session
cookies on ``nadesico.Customer/Login``.

Flow for declaring a ship-for-me parcel (captured from the web UI)::

    nadesico.Customer/Login                       -> session cookies
    ezShipOrder.OrderExpress/GetOrderListByStatus -> parcels "To submit to ship"
    ezShipOrder.OrderPublic/GetDeclaredCategories -> category tree (+ declaredMin)
    ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo -> save items/qty/value

Then "Submit to ship"::

    ezShipOrder.OrderExpress/GetOrderListByWarehouse -> itemIDs + charge weights
    mirror.MyOrder/UserGetRecentDeliveryAddresses    -> pickup stations / home
    ezShipOrder.OrderExpress/ReckonFee               -> fees for method + address
    ezShipOrder.OrderPublic/SubmitShipmentOrders     -> bill (paid on the website)
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

import httpx

from .models import (
    SHIPPING_ALIASES,
    Bill,
    Category,
    DeclaredItem,
    DeliveryAddress,
    Order,
    ShipmentQuote,
)

API_BASE = "https://sg-en-web-api.ezbuy.sg/api/"
WEB_ORIGIN = "https://ezbuy.sg"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"
)

STATUS_TO_PAY = "OrderListStatusToPay"
STATUS_SUBMIT_TO_SHIP = "OrderListStatusSubmitToShip"
STATUS_TO_RECEIVE = "OrderListStatusToReceive"

_LOGIN_MESSAGES = ("please login", "请先登录", "请登录", "not login")


class EzbuyError(RuntimeError):
    """The API answered, but reported a failure."""

    def __init__(self, method: str, message: str, payload: Any = None) -> None:
        super().__init__(f"{method}: {message}")
        self.method = method
        self.message = message
        self.payload = payload


class AuthError(EzbuyError):
    """Not logged in, or the session cookies have expired."""


def _failure(data: Any) -> str | None:
    """Return the error message if ``data`` is a failed response envelope.

    ezbuy uses three envelope shapes::

        {"result": {"result": false, "msg": "..."} , ...}   # most services
        {"result": {"code": "CodeLoginFail", "message": "..."}, ...}  # nadesico
        {"result": false, "msg": "..."}                     # SubmitForUpdateDeclaredInfo
    """
    if not isinstance(data, dict):
        return None
    result = data.get("result")
    if isinstance(result, bool):
        return None if result else str(data.get("msg") or "request failed")
    if isinstance(result, dict):
        if result.get("result") is False:
            return str(result.get("msg") or "request failed")
        code = result.get("code")
        if code is not None and code != "CodeOk":
            return str(result.get("message") or code)
    return None


class EzbuyClient:
    def __init__(
        self,
        cookies: Mapping[str, str] | None = None,
        *,
        base_url: str = API_BASE,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.cookies: dict[str, str] = dict(cookies or {})
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=timeout,
            headers={
                "accept": "application/json, text/javascript, */*; q=0.01",
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "origin": WEB_ORIGIN,
                "referer": WEB_ORIGIN + "/",
                "user-agent": USER_AGENT,
            },
        )
        self._categories: list[Category] | None = None

    # -- plumbing ---------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> EzbuyClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def call(self, method: str, payload: Mapping[str, Any] | None = None, *, check: bool = True) -> Any:
        """POST ``payload`` to ``/api/<method>`` and return the decoded JSON."""
        headers = {}
        if self.cookies:
            headers["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        response = self._http.post(
            method,
            content=json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")).encode(),
            headers=headers,
        )
        for name, value in response.cookies.items():
            self.cookies[name] = value
        response.raise_for_status()
        data = response.json()
        if check and (message := _failure(data)) is not None:
            error = AuthError if any(m in message.lower() for m in _LOGIN_MESSAGES) else EzbuyError
            raise error(method, message, data)
        return data

    # -- account ----------------------------------------------------------

    def login(self, email: str, password: str, *, ticket: str = "", randstr: str = "") -> dict[str, Any]:
        """Password login. The web UI also sends a Tencent slider-captcha
        ``ticket``/``randstr``; without them the server may refuse."""
        payload: dict[str, Any] = {
            "nicknameOrEmail": email,
            "password": password,
            "region": "RegionSG",
            "meta": {"source": "", "device": {"platform": "Website", "id": "", "token": "", "info": ""}},
        }
        if ticket:
            payload["slider"] = {"ticket": ticket, "randstr": randstr}
        data = self.call("nadesico.Customer/Login", payload)
        if data.get("check") not in (None, "", "SafetyCheckNothing"):
            raise AuthError("nadesico.Customer/Login", f"extra verification required: {data['check']}", data)
        return data.get("customer") or {}

    def customer_info(self) -> dict[str, Any]:
        return self.call("nadesico.Customer/GetCustomerInfo")

    # -- ship-for-me orders ------------------------------------------------

    def order_counts(self) -> dict[str, int]:
        data = self.call("ezShipOrder.OrderExpress/GetOrderListCount")
        return {k: int(v) for k, v in data.items() if k.endswith("Count")}

    def orders(self, status: str = STATUS_SUBMIT_TO_SHIP, *, page_size: int = 20) -> list[Order]:
        """All parcels in ``status`` (default: waiting to be submitted to ship)."""
        found: list[Order] = []
        offset = 0
        while True:
            data = self.call(
                "ezShipOrder.OrderExpress/GetOrderListByStatus",
                {"orderStatus": status, "offset": offset, "limit": page_size},
            )
            batch = [Order.from_api(o) for g in data.get("orderGroups") or [] for o in g.get("orders") or []]
            found.extend(batch)
            if len(batch) < page_size:
                return found
            offset += page_size

    def warehouse_orders(self, warehouse_id: str) -> list[dict[str, Any]]:
        """Raw per-warehouse listing (adds ``canEdit``, ``weightInfo``, shipping methods)."""
        data = self.call("ezShipOrder.OrderExpress/GetOrderListByWarehouse", {"warehouseId": warehouse_id})
        return data.get("orders") or []

    def find_order(self, ref: str, *, status: str = STATUS_SUBMIT_TO_SHIP) -> Order:
        """Look up a parcel by order id, order number (``SG…``) or tracking number."""
        matches = [o for o in self.orders(status) if o.matches(ref)]
        if not matches:
            raise LookupError(f"no order matching {ref!r}")
        return matches[0]

    def logistics(self, order_id: str) -> list[dict[str, Any]]:
        return self.call("ezShipOrder.OrderExpress/GetOrderLogistics", {"orderId": order_id}).get("trackList") or []

    # -- declarations -----------------------------------------------------

    def categories(self, *, refresh: bool = False) -> list[Category]:
        """Flattened list of declarable (leaf) categories."""
        if self._categories is None or refresh:
            data = self.call("ezShipOrder.OrderPublic/GetDeclaredCategories")
            flat: list[Category] = []
            for parent in data.get("categories") or []:
                subs = parent.get("subCategories") or []
                if not subs:
                    flat.append(Category.from_api(parent))
                flat.extend(Category.from_api(s, parent=parent.get("name", "")) for s in subs)
            self._categories = flat
        return self._categories

    def find_category(self, query: str) -> Category:
        """Resolve a category by id, exact name, or unique name substring (case-insensitive)."""
        cats = self.categories()
        q = query.strip().casefold()
        for test in (
            lambda c: c.id == query.strip(),
            lambda c: c.name.casefold() == q,
            lambda c: q in c.name.casefold(),
        ):
            hits = [c for c in cats if test(c)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                names = ", ".join(f"{c.name} [{c.id}]" for c in hits[:8])
                raise LookupError(f"category {query!r} is ambiguous: {names}")
        raise LookupError(f"no category matching {query!r}")

    def declare(self, order_id: str, items: Iterable[DeclaredItem]) -> None:
        """Replace the declared items of one parcel."""
        self.declare_many({order_id: list(items)})

    def declare_many(self, declarations: Mapping[str, Iterable[DeclaredItem]]) -> None:
        """Replace the declared items of several parcels in one request.

        The item list for each order is replaced wholesale — include every
        item, not just the ones that changed.
        """
        body = {
            "items": [
                {"id": order_id, "items": [item.to_api() for item in items]}
                for order_id, items in declarations.items()
            ]
        }
        if not any(entry["items"] for entry in body["items"]):
            raise ValueError("nothing to declare")
        self.call("ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo", body)

    # -- shipping (Submit to ship) ----------------------------------------

    def shipping_methods(self, region: str = "CN") -> list[dict[str, Any]]:
        data = self.call(
            "lme.Intl/GetShipmentMethods", {"regionCode": region, "catalogCode": "SG", "isShip4Me": True}
        )
        return data.get("items") or []

    def _ship_lines(self, orders: list[Order]) -> tuple[list[dict[str, Any]], int]:
        """ReckonFee ``items`` (needs the warehouse listing's itemIDs) and total charge weight (g)."""
        wanted = {o.id for o in orders}
        lines: list[dict[str, Any]] = []
        weight = 0
        seen: set[str] = set()
        for warehouse in dict.fromkeys(o.warehouse_id for o in orders):
            for row in self.warehouse_orders(warehouse):
                simple = row.get("simple") or {}
                oid = str(simple.get("id"))
                if oid not in wanted:
                    continue
                if not row.get("canEdit", True):
                    raise EzbuyError("GetOrderListByWarehouse", f"order {oid} cannot be shipped right now")
                items = simple.get("items") or []
                if not items:
                    raise ValueError(f"order {simple.get('orderNumber') or oid} has no declared items — run `ezbuy declare` first")
                lines.append({
                    "orderId": oid,
                    "itemInfos": [
                        {"itemID": str(i.get("itemID")), "qty": int(i.get("qty") or 1), "declaredValue": str(i.get("declaredValue") or "0")}
                        for i in items
                    ],
                })
                weight += int((row.get("weightInfo") or {}).get("chargeWeight") or 0)
                seen.add(oid)
        if missing := wanted - seen:
            raise LookupError(f"orders not found in their warehouse listing: {', '.join(sorted(missing))}")
        return lines, weight

    def delivery_addresses(self, weight_grams: int) -> list[DeliveryAddress]:
        """Saved pickup stations and home addresses usable for a parcel of this weight."""
        kg = round(weight_grams / 1000, 2)
        body = {"weight": kg, "stationWeight": kg, "originCode": "SG", "previousMethod": "", "subPackageNumber": ""}
        data = self.call("mirror.MyOrder/UserGetRecentDeliveryAddresses", body)
        recommended = ""
        try:
            rec = self.call("mirror.MyOrder/UserGetRecommendAddress", {"items": [{"groupId": "-1", "deliveryMethod": body}]})
            recommended = str(((rec.get("addresses") or [{}])[0].get("station") or {}).get("id") or "")
        except EzbuyError:
            pass
        addrs = data.get("addresses") or {}
        out = [DeliveryAddress.from_station(s, recommended=str(s.get("id")) == recommended) for s in addrs.get("stations") or []]
        out += [DeliveryAddress.from_home(h) for h in addrs.get("homeAddresses") or []]
        return out

    def reckon_fee(
        self, lines: list[dict[str, Any]], checkout_info: dict[str, Any] | None = None, *, save_declared: bool = False
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"items": lines}
        if checkout_info is not None:
            body["checkoutInfo"] = checkout_info
        body["isSaveDeclared"] = save_declared
        return self.call("ezShipOrder.OrderExpress/ReckonFee", body)

    def quote_shipment(
        self,
        orders: list[Order],
        *,
        method: str = "sea",
        address: str | DeliveryAddress | None = None,
    ) -> ShipmentQuote:
        """Price a shipment of ``orders`` by ``method`` to ``address``.

        ``method``: sea / air / sensitive, or an ezbuy method code / id / name.
        ``address``: a DeliveryAddress, an address id, a text fragment, or None
        for ezbuy's recommended (else first usable) address.
        """
        if not orders:
            raise ValueError("no orders to ship")
        lines, weight = self._ship_lines(orders)

        # 1. bare quote → which shipping methods these parcels allow + default elementInfo
        # (mirrors the web page: first call yields elementInfo, second the methods)
        first = self.reckon_fee(lines)
        element_info = (first.get("checkoutInfo") or {}).get("elementInfo") or {}
        empty = DeliveryAddress("0", "", "", "", "", "").to_delivery_info()
        base = self.reckon_fee(lines, {"deliveryInfo": empty, "elementInfo": element_info})
        checkout = base.get("checkoutInfo") or {}
        checkout.setdefault("elementInfo", element_info)
        methods = checkout.get("shippingMethods") or []
        want = SHIPPING_ALIASES.get(method.strip().lower(), method.strip())
        chosen = next(
            (m for m in methods if want.casefold() in {str(m.get(k, "")).casefold() for k in ("code", "id", "name", "tmsCode")}),
            None,
        )
        if chosen is None:
            offered = ", ".join(f"{m.get('name')} ({m.get('code')})" for m in methods) or "none"
            raise LookupError(f"shipping method {method!r} not available for these parcels; offered: {offered}")
        selected = [{**chosen, "isSelected": True}]

        # 2. delivery address
        if not isinstance(address, DeliveryAddress):
            usable = [a for a in self.delivery_addresses(weight) if not a.unavailable]
            if not usable:
                raise LookupError("no usable delivery address — add one on the website first")
            if address is None:
                dest = next((a for a in usable if a.recommended), usable[0])
            else:
                q = address.strip().casefold()
                hits = [a for a in usable if a.id == address.strip()] or [
                    a for a in usable if q in a.address.casefold() or q in a.name.casefold()
                ]
                if len(hits) != 1:
                    raise LookupError(
                        f"address {address!r} matches {len(hits)} entries; use an id from `ezbuy addresses`"
                    )
                dest = hits[0]
        else:
            dest = address

        # 3. priced quote with method + address
        info = {
            "deliveryInfo": dest.to_delivery_info(),
            "shippingMethods": selected,
            "elementInfo": checkout.get("elementInfo") or {},
        }
        priced = self.reckon_fee(lines, info)
        final = priced.get("checkoutInfo") or info
        final.setdefault("shippingMethods", selected)
        return ShipmentQuote(
            order_ids=[line["orderId"] for line in lines],
            fees=[(f.get("title", ""), f.get("value", "")) for f in priced.get("feeList") or []],
            total_fee=int(priced.get("totalFee") or 0),
            total_weight=int(priced.get("totalWeight") or weight),
            method=chosen,
            address=dest,
            checkout_info=final,
        )

    def submit_shipment(self, quote: ShipmentQuote) -> Bill:
        """Submit the quoted parcels to ship. Creates a bill to pay on ezbuy.sg."""
        data = self.call(
            "ezShipOrder.OrderPublic/SubmitShipmentOrders",
            {"orderIds": quote.order_ids, "checkoutInfo": quote.checkout_info},
        )
        return Bill(
            bill_id=str(data.get("billId", "")),
            bill_type=data.get("billType", ""),
            total_fee=int(data.get("totalFee") or 0),
        )
