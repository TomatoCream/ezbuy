"""Registering new incoming parcels (SubmitNewOrder), shapes from a captured session."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from ezbuy.models import guess_courier
from ezbuy.session import Session

from .test_client import FakeEzbuy

EXTRA = {
    "addedServices": [{"addedServiceType": "AddedServiceTypePhoto", "name": "Photo taking request", "fee": "1", "serviceId": "0"}],
    "companys": [{"id": "31", "name": "顺丰快递", "trackingNo": ""}, {"id": "33", "name": "圆通快递", "trackingNo": ""},
                 {"id": "34", "name": "中通快递", "trackingNo": ""}],
    "categorys": [{"id": "1107", "name": "Home Decoration", "isDefault": False, "declaredMin": "0", "subCategories": [
        {"id": "1219", "name": "Photo frame", "isDefault": False, "declaredMin": "300"},
        {"id": "1220", "name": "photo album", "isDefault": False, "declaredMin": "300"}]}],
}


class AddFake(FakeEzbuy):
    def __init__(self):
        super().__init__()
        self.submitted: set[str] = {"DUPLICATE1"}

    def __call__(self, request):
        method = request.url.path.removeprefix("/api/")
        body = json.loads(request.content or b"{}")
        match method:
            case "ezShipOrder.OrderExpress/GetWarehouseList":
                self.calls.append((method, body, request))
                return httpx.Response(200, json={"result": {"result": True}, "warehouses": [
                    {"id": "WarehouseTypeGuangzhou", "name": "Guangzhou", "isSuportAddItem": True},
                    {"id": "WarehouseTypeUSA", "name": "USA", "isSuportAddItem": True}]})
            case "ezShipOrder.OrderExpress/GetWarehouseExtraInfo":
                self.calls.append((method, body, request))
                return httpx.Response(200, json=EXTRA)
            case "ezShipOrder.OrderPublic/SubmitNewOrder":
                self.calls.append((method, body, request))
                no = body["order"]["carrierCompany"]["trackingNo"]
                if no in self.submitted:
                    return httpx.Response(200, json={"result": False, "msg": "Order with the same tracking number cannot be submitted twice."})
                self.submitted.add(no)
                return httpx.Response(200, json={"result": True, "msg": "Order submitted"})
        return super().__call__(request)


@pytest.fixture
def fake():
    return AddFake()


@pytest.fixture
def cli(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EZBUY_COOKIE", raising=False)
    Session(cookies={"sid": "x"}, account="me").save()
    import ezbuy.cli as cli

    real = cli.EzbuyClient
    monkeypatch.setattr(cli, "EzbuyClient", lambda cookies=None, **kw: real(cookies, transport=httpx.MockTransport(fake)))
    return cli


def _submits(fake):
    return [b for m, b, _ in fake.calls if m.endswith("SubmitNewOrder")]


def test_guess_courier():
    assert guess_courier("SF1234567890") == "sf"
    assert guess_courier("yt7660138709532") == "yto"
    assert guess_courier("78000000000001") is None
    assert guess_courier("SFX") is None


def test_add_payload_matches_web_ui(cli, fake):
    r = CliRunner().invoke(cli.app, ["add", "adamsmith", "-c", "sf", "-i", "photo album:1:2", "--remark", "remarks", "-y"])
    assert r.exit_code == 0, r.output
    # exactly what the browser sent in the captured session
    assert _submits(fake) == [{"order": {
        "warehouse": {"id": "WarehouseTypeGuangzhou", "name": "Guangzhou", "isSuportAddItem": True},
        "carrierCompany": {"id": "31", "name": "顺丰快递", "trackingNo": "adamsmith"},
        "addedServices": [],
        "items": [{"productName": "", "qty": 1,
                   "category": {"id": "1220", "name": "photo album", "isDefault": False, "declaredMin": "300"},
                   "declaredValue": "200"}],
        "remark": "remarks",
    }}]


def test_add_guesses_courier_and_photo(cli, fake):
    r = CliRunner().invoke(cli.app, ["add", "YT123456", "-i", "frame:2:3.5:wood", "--photo", "-y"])
    assert r.exit_code == 0, r.output
    order = _submits(fake)[0]["order"]
    assert order["carrierCompany"]["id"] == "33"
    assert order["addedServices"] == EXTRA["addedServices"]
    assert order["items"][0]["qty"] == 2 and order["items"][0]["declaredValue"] == "350"


def test_add_needs_courier_for_numeric_tracking(cli, fake):
    r = CliRunner().invoke(cli.app, ["add", "78000000000001", "-i", "photo album:1:3", "-y"])
    assert r.exit_code == 1
    assert "--courier" in r.output
    assert not _submits(fake)


def test_add_dry_run(cli, fake):
    r = CliRunner().invoke(cli.app, ["add", "SF1", "-i", "photo album:1:3", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert not _submits(fake)


def test_add_file_groups_and_reports_duplicates(cli, fake, tmp_path):
    f = tmp_path / "new.csv"
    f.write_text(
        "tracking,courier,category,qty,price,name\n"
        "SF100,,photo album,1,3,\n"
        "SF100,,Photo frame,2,4,oak\n"
        "DUPLICATE1,zto,photo album,1,3,\n"
    )
    r = CliRunner().invoke(cli.app, ["add-file", str(f), "-y"], env={"COLUMNS": "150"})
    assert r.exit_code == 1  # one parcel failed
    subs = _submits(fake)
    assert [(s["order"]["carrierCompany"]["trackingNo"], len(s["order"]["items"])) for s in subs] == [("SF100", 2), ("DUPLICATE1", 1)]
    assert "submitted twice" in r.output
