"""Submit-to-ship flow, payload shapes copied from a captured browser session."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from ezbuy import EzbuyClient
from ezbuy.session import Session

from .test_client import ORDERS, FakeEzbuy

ELEMENT = {"insuredEnabled": True, "isInsurance": False, "couponCode": "", "voucherId": "", "defaultVoucher": True}
SEA = {"id": "2", "name": "Sea", "desc": "Lowest shipping rate", "price": "$4.50", "code": "OceanShipping", "tmsCode": "Sea", "isSelected": True}
STATION = {
    "id": 10564, "stationName": "Blk 101 Example Ave 1", "stationAddress": "Blk 101 Example Ave 1",
    "maxWeight": 25, "isFree": True, "deliveryFee": "Free", "isUnavailable": False, "unavailableReason": "",
    "deliveryMethodCode": "NeighbourhoodStation", "shipToPhone": "+6500000000", "shipToName": "me",
}
STATION2 = {**STATION, "id": 10452, "stationName": "Blk 202 Sample Rd", "stationAddress": "Blk 202 Sample Rd"}
HOME = {"id": 100878421, "address": "1 Somewhere St #01-01", "userName": "Me", "telephone": "+6500000000",
        "deliveryFee": "", "isUnavailable": False, "unavailableReason": "", "deliveryMethodCode": "Home"}


def _row(oid, number, items, charge):
    return {"simple": {"id": oid, "orderNumber": number, "items": items}, "canEdit": True,
            "weightInfo": {"chargeWeight": str(charge)}, "availableShippingMethods": ["2"]}


class ShipFake(FakeEzbuy):
    def __call__(self, request):
        method = request.url.path.removeprefix("/api/")
        body = json.loads(request.content or b"{}")
        match method:
            case "ezShipOrder.OrderExpress/GetOrderListByWarehouse":
                self.calls.append((method, body, request))
                item = {"category": {"id": "1222", "name": "Postcard"}, "qty": 1, "declaredValue": "200", "itemID": "1"}
                return httpx.Response(200, json={"result": {"result": True}, "orders": [
                    _row("111", "SG1000", [], 44),
                    _row("222", "SG2000", [{**item, "qty": 2}], 396),
                ]})
            case "ezShipOrder.OrderExpress/ReckonFee":
                self.calls.append((method, body, request))
                info = body.get("checkoutInfo")
                if info is None:
                    return httpx.Response(200, json={"checkoutInfo": {"elementInfo": ELEMENT}, "totalFee": 0, "result": {"result": True}})
                resp = {"checkoutInfo": {**info, "shippingMethods": info.get("shippingMethods") or [SEA]},
                        "feeList": [{"title": "Shipping fee", "value": "$4.50"}, {"title": "Customs & Handling", "value": "$1.58"}],
                        "totalFee": 608, "totalWeight": 396, "result": {"result": True, "msg": ""}}
                return httpx.Response(200, json=resp)
            case "mirror.MyOrder/UserGetRecentDeliveryAddresses":
                self.calls.append((method, body, request))
                return httpx.Response(200, json={"result": {"result": True}, "addresses": {"stations": [STATION, STATION2], "homeAddresses": [HOME]}})
            case "mirror.MyOrder/UserGetRecommendAddress":
                self.calls.append((method, body, request))
                return httpx.Response(200, json={"result": {"result": True}, "addresses": [{"groupId": "-1", "station": STATION}]})
            case "ezShipOrder.OrderPublic/SubmitShipmentOrders":
                self.calls.append((method, body, request))
                return httpx.Response(200, json={"billId": "999", "billType": "ezship", "totalFee": 608, "result": {"result": True, "msg": ""}})
        return super().__call__(request)


@pytest.fixture
def fake():
    return ShipFake()


@pytest.fixture
def client(fake):
    return EzbuyClient({"sid": "x"}, transport=httpx.MockTransport(fake))


def test_quote_and_submit_sea(client, fake):
    orders = [o for o in client.orders() if o.order_number == "SG2000"]
    quote = client.quote_shipment(orders, method="sea")
    assert quote.total_fee == 608 and quote.address.id == "10564"  # recommended station
    assert quote.fees[0] == ("Shipping fee", "$4.50")

    reckons = [b for m, b, _ in fake.calls if m.endswith("ReckonFee")]
    assert reckons[0] == {"items": [{"orderId": "222", "itemInfos": [{"itemID": "1", "qty": 2, "declaredValue": "200"}]}], "isSaveDeclared": False}
    weights = [b for m, b, _ in fake.calls if m.endswith("UserGetRecentDeliveryAddresses")]
    assert weights[0]["weight"] == 0.4  # 396 g charge weight

    bill = client.submit_shipment(quote)
    assert bill.bill_id == "999" and bill.total_fee == 608
    method, body, _ = fake.calls[-1]
    assert method == "ezShipOrder.OrderPublic/SubmitShipmentOrders"
    assert body["orderIds"] == ["222"]
    assert body["checkoutInfo"]["shippingMethods"] == [SEA]
    assert body["checkoutInfo"]["elementInfo"] == ELEMENT
    assert body["checkoutInfo"]["deliveryInfo"] == {
        "deliveryMethodId": "10564", "deliveryMethodCode": "NeighbourhoodStation",
        "deliveryMethodName": "NeighbourhoodStation", "address": "Blk 101 Example Ave 1",
        "recipient": "me", "phone": "+6500000000", "pickupPeriodId": "0", "deliveryFee": "",
        "isRecommend": False, "deliveryTime": "",
    }


def test_address_choice_and_errors(client):
    orders = [o for o in client.orders() if o.order_number == "SG2000"]
    assert client.quote_shipment(orders, address="sample rd").address.id == "10452"
    assert client.quote_shipment(orders, address="100878421").address.kind == "Home"
    with pytest.raises(LookupError, match="matches 2"):
        client.quote_shipment(orders, address="blk")
    with pytest.raises(LookupError, match="not available"):
        client.quote_shipment(orders, method="air")
    undeclared = [o for o in client.orders() if o.order_number == "SG1000"]
    with pytest.raises(ValueError, match="no declared items"):
        client.quote_shipment(undeclared)


@pytest.fixture
def cli(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EZBUY_COOKIE", raising=False)
    Session(cookies={"sid": "x"}, account="me").save()
    import ezbuy.cli as cli

    real = cli.EzbuyClient
    monkeypatch.setattr(cli, "EzbuyClient", lambda cookies=None, **kw: real(cookies, transport=httpx.MockTransport(fake)))
    return cli


def test_cli_ship_dry_run_and_submit(cli, fake):
    r = CliRunner().invoke(cli.app, ["ship", "SG2000", "--dry-run"], env={"COLUMNS": "150"})
    assert r.exit_code == 0, r.output
    assert "$6.08" in r.output and "Sea" in r.output
    assert not any(m.endswith("SubmitShipmentOrders") for m, _, _ in fake.calls)

    r = CliRunner().invoke(cli.app, ["ship", "SG2000"], input="y\n", env={"COLUMNS": "150"})
    assert r.exit_code == 0, r.output
    assert "bill 999" in r.output
    assert fake.calls[-1][0].endswith("SubmitShipmentOrders")


def test_cli_ship_refuses_undeclared(cli, fake):
    r = CliRunner().invoke(cli.app, ["ship"])  # default = all waiting, SG1000 is undeclared
    assert r.exit_code == 1
    assert "SG1000" in r.output
    assert not any(m.endswith("SubmitShipmentOrders") for m, _, _ in fake.calls)
