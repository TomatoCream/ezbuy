"""Replay-style tests: payload shapes copied from a captured ezbuy.sg session."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from ezbuy import AuthError, DeclaredItem, EzbuyClient, EzbuyError, dollars_to_cents
from ezbuy.session import Session, parse_cookie_header

CATEGORIES = {
    "categories": [
        {"id": "1148", "name": "Cosmectis", "isDefault": False, "declaredMin": "0", "subCategories": [
            {"id": "854", "name": "Foundation", "isDefault": False, "declaredMin": "500"},
            {"id": "855", "name": "Lipstick", "isDefault": False, "declaredMin": "300"},
        ]},
        {"id": "1104", "name": "Toys", "isDefault": False, "declaredMin": "0", "subCategories": [
            {"id": "1094", "name": "soft toys", "isDefault": False, "declaredMin": "500"},
            {"id": "1095", "name": "Learning toys", "isDefault": False, "declaredMin": "500"},
        ]},
    ]
}


def _order(oid: str, number: str, tracking: str, items=None) -> dict:
    o = {
        "id": oid, "orderNumber": number,
        "warehouse": {"id": "WarehouseTypeGuangzhou", "name": "Guangzhou", "isSuportAddItem": False},
        "carrierCompany": {"id": "0", "name": "ZTO", "trackingNo": tracking},
        "createdDate": "1796542123", "status": "ReadyToShip_Code", "declaredValue": "0",
        "statusDescriptive": "Ready to ship",
    }
    if items:
        o["items"] = items
        o["declaredValue"] = str(sum(i["qty"] * int(i["declaredValue"]) for i in items))
    return o


ORDERS = {
    "result": {"result": True, "msg": "ok"},
    "total": "0",
    "orderGroups": [{"orders": [
        _order("111", "SG1000", "TRK1"),
        _order("222", "SG2000", "TRK2", items=[{
            "category": CATEGORIES["categories"][0]["subCategories"][0],
            "productName": "", "qty": 2, "packageCode": "", "declaredValue": "200", "itemID": "0",
        }]),
    ]}],
}


class FakeEzbuy:
    def __init__(self, logged_in: bool = True):
        self.logged_in = logged_in
        self.calls: list[tuple[str, dict, httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.removeprefix("/api/")
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body, request))
        assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
        if not self.logged_in and method != "ezShipOrder.OrderPublic/GetDeclaredCategories":
            return httpx.Response(200, json={"result": {"result": False, "msg": "please login."}})
        match method:
            case "ezShipOrder.OrderPublic/GetDeclaredCategories":
                return httpx.Response(200, json=CATEGORIES)
            case "ezShipOrder.OrderExpress/GetOrderListByStatus":
                return httpx.Response(200, json=ORDERS if body["offset"] == 0 else {**ORDERS, "orderGroups": []})
            case "ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo":
                return httpx.Response(200, json={"result": True, "msg": "succeed"},
                                      headers={"set-cookie": "refreshed=1; Path=/"})
            case "nadesico.Customer/GetCustomerInfo":
                return httpx.Response(200, json={"id": 1, "email": "a@b.c", "nickName": "me",
                                                 "result": {"result": True, "msg": "success"}})
        return httpx.Response(404)


@pytest.fixture
def fake():
    return FakeEzbuy()


@pytest.fixture
def client(fake):
    return EzbuyClient({"sid": "x"}, transport=httpx.MockTransport(fake))


def test_dollars_to_cents():
    assert dollars_to_cents("5") == 500
    assert dollars_to_cents("$12.345") == 1235
    assert dollars_to_cents("0.1") == 10
    with pytest.raises(ValueError):
        dollars_to_cents("abc")


def test_parse_cookie_header():
    assert parse_cookie_header("Cookie: a=1; b=x=y ;c=") == {"a": "1", "b": "x=y", "c": ""}


def test_orders_and_lookup(client, fake):
    orders = client.orders()
    assert [o.order_number for o in orders] == ["SG1000", "SG2000"]
    assert orders[1].items[0].category.name == "Foundation"
    assert orders[1].declared_value == 400
    assert client.find_order("trk2").id == "222"
    assert fake.calls[0][2].headers["cookie"] == "sid=x"
    with pytest.raises(LookupError):
        client.find_order("nope")


def test_find_category(client):
    assert client.find_category("foundation").id == "854"
    assert client.find_category("854").name == "Foundation"
    assert client.find_category("lip").name == "Lipstick"
    with pytest.raises(LookupError, match="ambiguous"):
        client.find_category("toys")


def test_declare_payload_matches_web_ui(client, fake):
    cat = client.find_category("Foundation")
    client.declare("30140975255364196", [DeclaredItem(cat, qty=1, unit_value=500)])
    method, body, _ = fake.calls[-1]
    assert method == "ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo"
    # exactly what the browser sent in the captured session
    assert body == {"items": [{"id": "30140975255364196", "items": [{
        "productName": "", "qty": 1,
        "category": {"id": "854", "name": "Foundation", "isDefault": False, "declaredMin": "500"},
        "declaredValue": "500",
    }]}]}
    assert client.cookies["refreshed"] == "1"


def test_errors(fake):
    c = EzbuyClient(transport=httpx.MockTransport(FakeEzbuy(logged_in=False)))
    with pytest.raises(AuthError):
        c.orders()

    def dup(request):
        return httpx.Response(200, json={"result": False, "msg": "Request has been submitted."})

    c = EzbuyClient(transport=httpx.MockTransport(dup))
    with pytest.raises(EzbuyError, match="already|submitted"):
        c.declare("1", [DeclaredItem(client_cat(), 1, 500)])


def client_cat():
    from ezbuy import Category
    return Category("854", "Foundation", 500)


def test_declared_item_validation():
    with pytest.raises(ValueError):
        DeclaredItem(client_cat(), qty=0, unit_value=500)
    assert DeclaredItem(client_cat(), qty=1, unit_value=400).below_minimum


# ---------------------------------------------------------------- CLI


@pytest.fixture
def cli_env(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EZBUY_COOKIE", raising=False)
    Session(cookies={"sid": "x"}, account="me").save()
    import ezbuy.cli as cli

    real = cli.EzbuyClient
    monkeypatch.setattr(cli, "EzbuyClient", lambda cookies=None, **kw: real(cookies, transport=httpx.MockTransport(fake)))
    return cli


def test_cli_declare(cli_env, fake):
    r = CliRunner().invoke(cli_env.app, ["declare", "SG1000", "-i", "Foundation:2:5.50:Fenty", "-i", "lipstick:1:3", "-y"])
    assert r.exit_code == 0, r.output
    _, body, _ = fake.calls[-1]
    items = body["items"][0]["items"]
    assert body["items"][0]["id"] == "111"
    assert [(i["category"]["id"], i["qty"], i["declaredValue"], i["productName"]) for i in items] == [
        ("854", 2, "550", "Fenty"), ("855", 1, "300", ""),
    ]


def test_cli_declare_dry_run_does_not_submit(cli_env, fake):
    r = CliRunner().invoke(cli_env.app, ["declare", "TRK1", "-i", "Foundation:1:5", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert all(m != "ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo" for m, _, _ in fake.calls)


def test_cli_declare_file_groups_by_order(cli_env, fake, tmp_path):
    f = tmp_path / "items.csv"
    f.write_text("order,category,qty,price,name\nSG1000,Foundation,1,5,\nSG2000,soft toys,3,6.5,bear\nSG1000,Lipstick,2,3,\n")
    r = CliRunner().invoke(cli_env.app, ["declare-file", str(f), "-y"])
    assert r.exit_code == 0, r.output
    _, body, _ = fake.calls[-1]
    assert [(e["id"], len(e["items"])) for e in body["items"]] == [("111", 2), ("222", 1)]


def test_cli_unknown_order(cli_env):
    r = CliRunner().invoke(cli_env.app, ["declare", "SG999", "-i", "Foundation:1:5", "-y"])
    assert r.exit_code == 1


# ------------------------------------------------- cURL / clipboard login

from ezbuy.session import cookies_from_curl, extract_cookies  # noqa: E402

CURL_H = r"""curl 'https://sg-en-web-api.ezbuy.sg/api/ezShipOrder.OrderExpress/GetOrderListCount' \
  -H 'accept: application/json, text/javascript, */*; q=0.01' \
  -H 'content-type: application/x-www-form-urlencoded; charset=UTF-8' \
  -H 'cookie: sid=abc; ez_cookie_id=f00; x=a=b' \
  -H 'origin: https://ezbuy.sg' \
  --data-raw '{}'"""

CURL_B = r"""curl 'https://sg-en-web-api.ezbuy.sg/api/nadesico.Customer/GetCustomerInfo' \
  -H 'accept: */*' \
  -b 'sid=abc; other=1' \
  --data-raw $'{"a":"it\'s"}'"""


def test_cookies_from_curl_header_and_b_forms():
    url, c = cookies_from_curl(CURL_H)
    assert url.endswith("GetOrderListCount")
    assert c == {"sid": "abc", "ez_cookie_id": "f00", "x": "a=b"}
    assert cookies_from_curl(CURL_B)[1] == {"sid": "abc", "other": "1"}


def test_extract_cookies_strict():
    assert extract_cookies(CURL_H, strict=True)["sid"] == "abc"
    assert extract_cookies("curl 'https://example.com' -b 'sid=1'", strict=True) == {}
    assert extract_cookies("a=b some random clipboard text", strict=True) == {}
    assert extract_cookies("cookie: sid=1", strict=True) == {"sid": "1"}
    assert extract_cookies("sid=1; y=2") == {"sid": "1", "y": "2"}


@pytest.fixture
def no_session(tmp_path, monkeypatch, fake):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EZBUY_COOKIE", raising=False)
    import ezbuy.cli as cli

    real = cli.EzbuyClient
    monkeypatch.setattr(cli, "EzbuyClient", lambda cookies=None, **kw: real(cookies, transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    return cli


def test_auto_login_from_clipboard(no_session, monkeypatch, fake):
    monkeypatch.setattr(no_session, "read_clipboard", lambda: CURL_H)
    r = CliRunner().invoke(no_session.app, ["orders"])
    assert r.exit_code == 0, r.output
    assert "logged in" in r.output and "SG1000" in r.output
    assert Session.load().cookies["sid"] == "abc"


def test_prompts_then_reads_clipboard_on_enter(no_session, monkeypatch):
    clips = iter([None, CURL_B])  # empty at first, filled after the user copies
    monkeypatch.setattr(no_session, "read_clipboard", lambda: next(clips))
    r = CliRunner().invoke(no_session.app, ["auth", "cookie"], input="\n")
    assert r.exit_code == 0, r.output
    assert "Copy as cURL" in r.output
    assert Session.load().cookies == {"sid": "abc", "other": "1"}


def test_accepts_pasted_multiline_curl(no_session, monkeypatch):
    monkeypatch.setattr(no_session, "read_clipboard", lambda: None)
    r = CliRunner().invoke(no_session.app, ["auth", "cookie"], input=CURL_H + "\n")
    assert r.exit_code == 0, r.output
    assert Session.load().cookies["ez_cookie_id"] == "f00"


def test_rejected_cookies_reprompt(no_session, monkeypatch, fake):
    monkeypatch.setattr(no_session, "read_clipboard", lambda: None)
    fake.logged_in = False
    r = CliRunner().invoke(no_session.app, ["auth", "cookie"], input="sid=bad\nsid=bad\nsid=bad\n")
    assert r.exit_code == 1
    assert r.output.count("rejected") == 3
    assert not Session.load().cookies


def test_piped_stdin(no_session, monkeypatch):
    monkeypatch.setattr(no_session, "_interactive", lambda: False)
    r = CliRunner().invoke(no_session.app, ["auth", "cookie"], input=CURL_B)
    assert r.exit_code == 0, r.output
    assert Session.load().cookies["other"] == "1"


def test_quoted_cookie_value_kept_intact():
    # ezbuy's session cookie value contains a comma, so the browser quotes it
    cmd = """curl --url 'https://sg-en-web-api.ezbuy.sg/api/x' \\
  -b 'Guest=1; 65_customer="AB12,DPSW:xyz"' \\
  --data-raw '{}'"""
    assert cookies_from_curl(cmd)[1] == {"Guest": "1", "65_customer": '"AB12,DPSW:xyz"'}


def test_orders_pages_until_empty_and_merges_history():
    """Pages hold variable-size shipment groups; a short page is NOT the last."""
    def mk(i):
        return {"id": str(i), "orderNumber": f"SG{i}", "createdDate": str(1000 + i)}

    pages = {
        "DateGapLatestThreeMonth": [[{"orders": [mk(1), mk(2)]}], [{"orders": [mk(3)]}, {"orders": [mk(2)]}], []],
        "DateGapBeforeThreeMonth": [[{"orders": [mk(9)]}], []],
    }

    def handler(request):
        body = json.loads(request.content)
        groups = pages[body["dateGap"]][body["offset"] // body["limit"]]
        return httpx.Response(200, json={"result": {"result": True}, "orderGroups": groups})

    c = EzbuyClient(transport=httpx.MockTransport(handler))
    assert [o.id for o in c.orders("OrderListStatusAll", date_gap="DateGapLatestThreeMonth")] == ["1", "2", "3"]
    assert [o.id for o in c.history()] == ["9", "3", "2", "1"]  # merged, newest first
