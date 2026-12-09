"""``ezbuy`` command line: log in, list ship-for-me parcels, declare their contents."""

from __future__ import annotations

import csv
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from rich.console import Console
from rich.table import Table

from .client import (
    STATUS_ALL,
    STATUS_SUBMIT_TO_SHIP,
    STATUS_TO_PAY,
    STATUS_TO_RECEIVE,
    AuthError,
    EzbuyClient,
    EzbuyError,
)
from .models import DeclaredItem, DeliveryAddress, Order, ShipmentQuote, cents_to_dollars, dollars_to_cents
from .clipboard import read_clipboard
from .session import Session, cookies_from_har, extract_cookies, session_path

app = typer.Typer(add_completion=False, no_args_is_help=True, help="ezbuy.sg command-line client.")
auth_app = typer.Typer(no_args_is_help=True, help="Manage the saved ezbuy login session.")
app.add_typer(auth_app, name="auth")

console = Console()
err = Console(stderr=True)

STATUSES = {"all": STATUS_ALL, "submit": STATUS_SUBMIT_TO_SHIP, "pay": STATUS_TO_PAY, "receive": STATUS_TO_RECEIVE}


def _fail(message: str, code: int = 1) -> typer.Exit:
    err.print(f"[red]error:[/] {message}")
    return typer.Exit(code)


CURL_HELP = """\
[bold]No ezbuy session yet.[/] Grab one from your browser:
  1. Log in at https://ezbuy.sg
  2. DevTools (F12) → Network → filter [cyan]sg-en-web-api[/]
  3. Right-click any request → Copy → [bold]Copy as cURL (bash)[/]
Then press [bold]Enter[/] to read it from the clipboard — or paste it (or just the cookie) below."""


def _interactive() -> bool:
    return sys.stdin.isatty()


def _verify(cookies: dict[str, str]) -> Session | None:
    """Check cookies against the API; save and return the session if they work."""
    with EzbuyClient(cookies) as client:
        try:
            info = client.customer_info()
        except (EzbuyError, httpx.HTTPError) as exc:
            err.print(f"[yellow]those cookies were rejected:[/] {getattr(exc, 'message', exc)}")
            return None
    account = info.get("email") or info.get("nickName") or str(info.get("id"))
    session = Session(cookies=client.cookies, account=account)
    path = session.save()
    console.print(f"[green]logged in[/] as {account} (session saved to {path})")
    return session


def _read_paste(first: str) -> str:
    """Collect a multi-line bash cURL paste (lines ending in a backslash)."""
    lines = [first]
    while lines[-1].rstrip().endswith("\\"):
        try:
            lines.append(input())
        except EOFError:
            break
    return "\n".join(lines)


def _session_from_clipboard() -> Session | None:
    clip = read_clipboard()
    if not clip:
        return None
    cookies = extract_cookies(clip, strict=True)
    if not cookies:
        return None
    console.print(f"found an ezbuy request in the clipboard ({len(cookies)} cookies)")
    return _verify(cookies)


def _acquire_session(*, attempts: int = 3) -> Session:
    """Clipboard first; otherwise ask the user to copy the request as cURL, or paste it."""
    if session := _session_from_clipboard():
        return session
    console.print(CURL_HELP)
    for _ in range(attempts):
        try:
            line = input("cURL / cookie (Enter = read clipboard): ")
        except EOFError:
            break
        if not line.strip():
            clip = read_clipboard()
            if not clip:
                err.print("[yellow]clipboard is empty (or no wl-paste/xclip/xsel/pbpaste) — paste the command instead[/]")
                continue
            cookies = extract_cookies(clip, strict=True)
            if not cookies:
                err.print("[yellow]clipboard doesn't hold a cURL command for sg-en-web-api.ezbuy.sg[/]")
                continue
        else:
            cookies = extract_cookies(_read_paste(line))
            if not cookies:
                err.print("[yellow]no cookies found in that text[/]")
                continue
        if session := _verify(cookies):
            return session
    raise _fail("no valid ezbuy session — try again with `ezbuy auth cookie`")


@contextmanager
def _client(require_login: bool = True) -> Iterator[EzbuyClient]:
    session = Session.load()
    if require_login and not session.cookies:
        if not _interactive():
            raise _fail("not logged in — run `ezbuy auth cookie` (or `ezbuy auth login`) first")
        session = _acquire_session()
    client = EzbuyClient(session.cookies)
    try:
        yield client
    except AuthError as exc:
        raise _fail(f"{exc.message} — session expired? re-run `ezbuy auth cookie`") from exc
    except (EzbuyError, LookupError, ValueError) as exc:
        raise _fail(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise _fail(f"HTTP error: {exc}") from exc
    finally:
        # keep any cookies the server refreshed
        if session.account != "(EZBUY_COOKIE)" and client.cookies and client.cookies != session.cookies:
            session.cookies = client.cookies
            session.save()
        client.close()


def _print_json(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False, default=str))


@app.callback(invoke_without_command=True)
def cli(
    version: Annotated[bool, typer.Option("--version", help="Print version and exit.")] = False,
) -> None:
    if version:
        console.print(pkg_version("ezbuy"))
        raise typer.Exit()


# --------------------------------------------------------------------- auth


@auth_app.command("cookie")
def auth_cookie(
    text: Annotated[
        str | None,
        typer.Argument(help="A 'Copy as cURL (bash)' command or a raw Cookie header value."),
    ] = None,
    har: Annotated[
        Path | None, typer.Option("--har", help="Extract cookies from a HAR exported WITH sensitive data.")
    ] = None,
) -> None:
    """Save a session from your logged-in browser.

    With no arguments: uses an ezbuy cURL command already in the clipboard,
    otherwise asks you to copy one (DevTools → Network → right-click a
    sg-en-web-api.ezbuy.sg request → Copy as cURL (bash)) or paste it.
    Piped stdin works too:  wl-paste | ezbuy auth cookie
    """
    if har:
        cookies = cookies_from_har(har)
        if not cookies:
            raise _fail("no ezbuy cookies in that HAR (Chrome's default export strips them)")
    elif text is not None or not _interactive():
        cookies = extract_cookies(text if text is not None else sys.stdin.read())
        if not cookies:
            raise _fail("no cookies found in that input")
    else:
        _acquire_session()
        return
    if _verify(cookies) is None:
        raise typer.Exit(1)


@auth_app.command("login")
def auth_login(
    email: Annotated[str, typer.Option(prompt=True, help="Email or nickname.")],
    password: Annotated[str, typer.Option(prompt=True, hide_input=True)],
    ticket: Annotated[str, typer.Option(help="Tencent slider-captcha ticket, if you have one.")] = "",
    randstr: Annotated[str, typer.Option(help="Tencent slider-captcha randstr.")] = "",
) -> None:
    """Log in with email + password.

    The website protects login with a slider captcha; if the server insists on
    it, use `ezbuy auth cookie` instead.
    """
    with EzbuyClient() as client:
        try:
            customer = client.login(email, password, ticket=ticket, randstr=randstr)
        except EzbuyError as exc:
            raise _fail(f"login failed: {exc.message}\nUse `ezbuy auth cookie` with your browser's cookie.") from exc
        if not client.cookies:
            raise _fail("login accepted but the server set no cookies; use `ezbuy auth cookie`")
        account = customer.get("email") or email
        path = Session(cookies=client.cookies, account=account).save()
    console.print(f"[green]logged in[/] as {account} (session saved to {path})")


@auth_app.command("status")
def auth_status() -> None:
    """Check whether the saved session still works."""
    with _client() as client:
        info = client.customer_info()
        counts = client.order_counts()
    console.print(f"[green]logged in[/] as {info.get('nickName')} <{info.get('email')}> (id {info.get('id')})")
    console.print(
        f"ship-for-me: {counts.get('submitToShipCount', 0)} to submit, "
        f"{counts.get('toPayCount', 0)} to pay, {counts.get('toReceiveCount', 0)} to receive"
    )


@auth_app.command("logout")
def auth_logout() -> None:
    """Delete the saved session."""
    removed = Session.clear()
    console.print(f"removed {session_path()}" if removed else "no saved session")


# ------------------------------------------------------------------- orders


def _fmt_date(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""


def _order_table(orders: list[Order]) -> Table:
    table = Table(title="Ship-for-me parcels", show_lines=True)
    for col in ("Order no.", "Id", "Warehouse", "Status", "Carrier / tracking", "Created", "Declared items", "Total"):
        table.add_column(col, justify="right" if col == "Total" else "left")
    for o in orders:
        items = "\n".join(
            f"{i.qty} × {i.category.name} @ ${cents_to_dollars(i.unit_value)}"
            + (f" ({i.product_name})" if i.product_name else "")
            for i in o.items
        ) or "[yellow]not declared[/]"
        table.add_row(
            o.order_number,
            o.id,
            o.warehouse_name,
            o.status,
            f"{o.carrier}\n{o.tracking_no}",
            _fmt_date(o.created),
            items,
            f"${cents_to_dollars(o.declared_value)}",
        )
    return table


@app.command("orders")
def orders_cmd(
    status: Annotated[str, typer.Option(help="submit | pay | receive | all (full history)")] = "submit",
    undeclared: Annotated[bool, typer.Option("--undeclared", help="Only parcels with no items declared.")] = False,
    search: Annotated[str | None, typer.Option("--search", "-s", help="Filter by order no., tracking, category or status text.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Show at most N (0 = all).")] = 0,
    csv_out: Annotated[Path | None, typer.Option("--csv", help="Write the list to a CSV file.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Raw JSON output.")] = False,
) -> None:
    """List ship-for-me parcels (default: those waiting to be submitted to ship)."""
    if status not in STATUSES:
        raise _fail(f"--status must be one of {', '.join(STATUSES)}")
    with _client() as client:
        orders = client.orders(STATUSES[status])
    if undeclared:
        orders = [o for o in orders if not o.is_declared]
    if search:
        q = search.casefold()
        orders = [
            o for o in orders
            if q in " ".join([o.order_number, o.tracking_no, o.carrier, o.status, o.warehouse_name,
                              *(i.category.name for i in o.items), *(i.product_name for i in o.items)]).casefold()
        ]
    total = len(orders)
    if limit:
        orders = orders[:limit]
    if csv_out:
        with csv_out.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["order_number", "id", "created", "status", "warehouse", "carrier", "tracking", "items", "declared_total"])
            for o in orders:
                items = "; ".join(f"{i.qty}x {i.category.name} @ {cents_to_dollars(i.unit_value)}" for i in o.items)
                w.writerow([o.order_number, o.id, _fmt_date(o.created), o.status, o.warehouse_name, o.carrier,
                            o.tracking_no, items, cents_to_dollars(o.declared_value)])
        console.print(f"wrote {len(orders)} parcel(s) to {csv_out}")
        return
    if as_json:
        _print_json([o.raw for o in orders])
    elif not orders:
        console.print("no parcels")
    else:
        console.print(_order_table(orders))
        if len(orders) < total:
            console.print(f"[dim]showing {len(orders)} of {total}[/]")
        else:
            console.print(f"[dim]{total} parcel(s)[/]")


@app.command("categories")
def categories_cmd(
    query: Annotated[str | None, typer.Argument(help="Filter by name substring.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List declarable item categories and their minimum declared value."""
    with _client(require_login=False) as client:
        cats = client.categories()
    if query:
        q = query.casefold()
        cats = [c for c in cats if q in c.name.casefold() or q in c.parent.casefold() or c.id == query]
    if as_json:
        _print_json([{**c.to_api(), "parent": c.parent} for c in cats])
        return
    table = Table(title="Declared-item categories")
    for col in ("Id", "Group", "Category", "Min / unit"):
        table.add_column(col, justify="right" if col.startswith("Min") else "left")
    for c in cats:
        table.add_row(c.id, c.parent, c.name, f"${cents_to_dollars(c.declared_min)}")
    console.print(table)


# ------------------------------------------------------------------ declare


@dataclass
class _Row:
    order: str
    category: str
    qty: int
    price: str
    name: str = ""


def _parse_item_spec(spec: str) -> tuple[str, int, str, str]:
    """``CATEGORY:QTY:PRICE[:NAME]`` → parts."""
    parts = spec.split(":", 3)
    if len(parts) < 3:
        raise ValueError(f"bad --item {spec!r}; expected CATEGORY:QTY:PRICE[:NAME]")
    category, qty, price = (p.strip() for p in parts[:3])
    return category, int(qty), price, parts[3].strip() if len(parts) == 4 else ""


def _rows_from_file(path: Path) -> list[_Row]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        records = json.loads(text)
        if isinstance(records, dict):
            records = records.get("items", [])
    else:
        records = list(csv.DictReader(text.splitlines()))
    rows = []
    for n, r in enumerate(records, 1):
        r = {str(k).strip().lower(): v for k, v in r.items()}
        try:
            rows.append(
                _Row(
                    order=str(r["order"]).strip(),
                    category=str(r["category"]).strip(),
                    qty=int(r.get("qty") or 1),
                    price=str(r["price"]).strip(),
                    name=str(r.get("name") or "").strip(),
                )
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{path}: row {n}: need order, category, qty, price ({exc})") from exc
    return rows


def _build(client: EzbuyClient, rows: list[_Row]) -> dict[str, tuple[Order, list[DeclaredItem]]]:
    """Resolve order refs and categories; group items per order."""
    orders = client.orders(STATUS_SUBMIT_TO_SHIP)
    plan: dict[str, tuple[Order, list[DeclaredItem]]] = {}
    for row in rows:
        order = next((o for o in orders if o.matches(row.order)), None)
        if order is None:
            raise LookupError(f"no parcel waiting to ship matches {row.order!r} (see `ezbuy orders`)")
        item = DeclaredItem(
            category=client.find_category(row.category),
            qty=row.qty,
            unit_value=dollars_to_cents(row.price),
            product_name=row.name,
        )
        plan.setdefault(order.id, (order, []))[1].append(item)
    return plan


def _show_plan(plan: dict[str, tuple[Order, list[DeclaredItem]]]) -> bool:
    table = Table(title="Declaration to submit", show_lines=False)
    for col in ("Order no.", "Tracking", "Category", "Name", "Qty", "Unit $", "Line $", "Replaces"):
        table.add_column(col, justify="right" if col in ("Qty", "Unit $", "Line $") else "left")
    warned = False
    for order, items in plan.values():
        old = ", ".join(f"{i.qty}×{i.category.name}@{cents_to_dollars(i.unit_value)}" for i in order.items) or "—"
        for n, item in enumerate(items):
            unit = f"${cents_to_dollars(item.unit_value)}"
            if item.below_minimum:
                warned = True
                unit = f"[yellow]{unit} < min ${cents_to_dollars(item.category.declared_min)}[/]"
            table.add_row(
                order.order_number if n == 0 else "",
                order.tracking_no if n == 0 else "",
                item.category.name,
                item.product_name,
                str(item.qty),
                unit,
                f"${cents_to_dollars(item.total)}",
                old if n == 0 else "",
            )
        table.add_row("", "", "", "[bold]order total[/]", "", "", f"[bold]${cents_to_dollars(sum(i.total for i in items))}[/]", "")
    console.print(table)
    return warned


def _submit(rows: list[_Row], yes: bool, dry_run: bool) -> None:
    with _client() as client:
        plan = _build(client, rows)
        warned = _show_plan(plan)
        if warned:
            err.print("[yellow]warning:[/] some unit values are below the category minimum; ezbuy may reject or revalue them.")
        if dry_run:
            console.print("[dim]dry run — nothing submitted[/]")
            return
        if not yes and not typer.confirm("Submit this declaration?"):
            raise typer.Exit(1)
        client.declare_many({oid: items for oid, (_, items) in plan.items()})
    console.print(f"[green]submitted[/] declarations for {len(plan)} parcel(s)")


@app.command("declare")
def declare_cmd(
    order: Annotated[str, typer.Argument(help="Order id, order number (SG…) or tracking number.")],
    item: Annotated[
        list[str],
        typer.Option(
            "--item", "-i",
            help="CATEGORY:QTY:PRICE[:NAME]  — PRICE is S$ per unit, e.g. 'Foundation:2:5.00:Fenty foundation'. Repeatable.",
        ),
    ],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show what would be submitted, then stop.")] = False,
) -> None:
    """Declare the items, quantities and prices of one parcel.

    Replaces whatever is currently declared on that parcel.
    """
    try:
        rows = [_Row(order, *_parse_item_spec(spec)) for spec in item]
    except ValueError as exc:
        raise _fail(str(exc)) from exc
    _submit(rows, yes, dry_run)


@app.command("declare-file")
def declare_file_cmd(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="CSV or JSON file.")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Declare many parcels from a file.

    CSV header: order,category,qty,price,name   (JSON: a list of objects with the same keys).
    Rows with the same order are grouped; each listed order's declaration is replaced.
    """
    try:
        rows = _rows_from_file(path)
    except (ValueError, json.JSONDecodeError) as exc:
        raise _fail(str(exc)) from exc
    if not rows:
        raise _fail("no rows in file")
    _submit(rows, yes, dry_run)


# --------------------------------------------------------------------- ship


def _pick_orders(client: EzbuyClient, refs: list[str] | None) -> list[Order]:
    pending = client.orders(STATUS_SUBMIT_TO_SHIP)
    if not refs:
        if not pending:
            raise LookupError("no parcels waiting to be submitted to ship")
        return pending
    picked: list[Order] = []
    for ref in refs:
        order = next((o for o in pending if o.matches(ref)), None)
        if order is None:
            raise LookupError(f"no parcel waiting to ship matches {ref!r} (see `ezbuy orders`)")
        if order not in picked:
            picked.append(order)
    return picked


def _by_warehouse(orders: list[Order]) -> dict[str, list[Order]]:
    groups: dict[str, list[Order]] = {}
    for o in orders:
        groups.setdefault(o.warehouse_id, []).append(o)
    return groups


def _address_table(addresses: list[DeliveryAddress]) -> Table:
    table = Table(title="Delivery addresses")
    for col in ("Id", "Type", "Address", "Recipient", "Fee", ""):
        table.add_column(col)
    for a in addresses:
        flag = "[green]recommended[/]" if a.recommended else ""
        if a.unavailable:
            flag = f"[red]{a.unavailable}[/]"
        table.add_row(a.id, a.kind, a.address, f"{a.recipient} {a.phone}", a.fee, flag)
    return table


def _show_quote(quote: ShipmentQuote, orders: list[Order]) -> None:
    by_id = {o.id: o for o in orders}
    table = Table(title=f"Ship {len(quote.order_ids)} parcel(s) by {quote.method.get('name')}", show_header=False)
    table.add_column(style="bold")
    table.add_column()
    parcels = "\n".join(
        f"{by_id[i].order_number}  {by_id[i].tracking_no}  "
        + ", ".join(f"{it.qty}×{it.category.name}" for it in by_id[i].items)
        for i in quote.order_ids if i in by_id
    )
    table.add_row("Parcels", parcels)
    table.add_row("Weight", f"{quote.total_weight / 1000:.2f} kg (charged)")
    table.add_row("Method", f"{quote.method.get('name')} ({quote.method.get('code')}) {quote.method.get('price', '')}")
    table.add_row("Deliver to", f"{quote.address.address}\n{quote.address.recipient} {quote.address.phone}  [dim]id {quote.address.id}[/]")
    for title, value in quote.fees:
        table.add_row(title, value)
    table.add_row("Total", f"[bold]${cents_to_dollars(quote.total_fee)}[/]")
    console.print(table)


@app.command("addresses")
def addresses_cmd(
    orders: Annotated[list[str] | None, typer.Argument(help="Parcels to size the shipment by (default: all waiting).")] = None,
) -> None:
    """List your pickup stations / home addresses usable for a shipment."""
    with _client() as client:
        picked = _pick_orders(client, orders)
        _, weight = client._ship_lines(picked)
        console.print(_address_table(client.delivery_addresses(weight)))


@app.command("ship")
def ship_cmd(
    orders: Annotated[
        list[str] | None,
        typer.Argument(help="Order numbers / ids / tracking numbers (default: every parcel waiting to ship)."),
    ] = None,
    method: Annotated[str, typer.Option("--method", "-m", help="sea | air | sensitive (or an ezbuy method code).")] = "sea",
    address: Annotated[
        str | None,
        typer.Option("--address", "-a", help="Address id or text fragment (see `ezbuy addresses`). Default: recommended."),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only show the quote.")] = False,
) -> None:
    """Submit parcels to ship ("Submit to ship"): quote, confirm, create the bill.

    Payment (card / 3-D Secure) is then done on the website.
    """
    with _client() as client:
        picked = _pick_orders(client, orders)
        if undeclared := [o.order_number for o in picked if not o.is_declared]:
            raise _fail(f"declare these first (`ezbuy declare`): {', '.join(undeclared)}")
        quotes = []
        for group in _by_warehouse(picked).values():
            quote = client.quote_shipment(group, method=method, address=address)
            _show_quote(quote, group)
            quotes.append(quote)
        if dry_run:
            console.print("[dim]dry run — nothing submitted[/]")
            return
        total = sum(q.total_fee for q in quotes)
        if not yes and not typer.confirm(f"Submit to ship and create a bill for ${cents_to_dollars(total)}?"):
            raise typer.Exit(1)
        for quote in quotes:
            bill = client.submit_shipment(quote)
            console.print(
                f"[green]submitted[/] {len(quote.order_ids)} parcel(s) — bill {bill.bill_id}, "
                f"${cents_to_dollars(bill.total_fee)} to pay"
            )
    console.print("Pay at https://ezbuy.sg → My Orders → Ship for Me → To Pay")


# ------------------------------------------------------- add new parcels


@app.command("couriers")
def couriers_cmd(
    warehouse: Annotated[str, typer.Option("--warehouse", "-w", help="guangzhou | usa")] = "guangzhou",
) -> None:
    """List the couriers (and add-on services) a warehouse accepts."""
    with _client() as client:
        wh = client.find_warehouse(warehouse)
        info = client.warehouse_info(wh.id)
    table = Table(title=f"Couriers — {wh.name} warehouse")
    for col in ("Id", "Name", "Use as --courier"):
        table.add_column(col)
    for c in info.couriers:
        table.add_row(c.id, c.name, ", ".join(c.aliases))
    console.print(table)
    for svc in info.services:
        console.print(f"[dim]add-on: {svc.get('name')} (${svc.get('fee')}/parcel) — use --photo[/]")


@dataclass
class _NewRow:
    tracking: str
    category: str
    qty: int
    price: str
    name: str = ""
    courier: str = ""
    warehouse: str = "guangzhou"
    remark: str = ""
    photo: bool = False


def _new_rows_from_file(path: Path) -> list[_NewRow]:
    text = path.read_text(encoding="utf-8-sig")
    records = json.loads(text) if path.suffix.lower() == ".json" else list(csv.DictReader(text.splitlines()))
    if isinstance(records, dict):
        records = records.get("items", [])
    rows = []
    for n, r in enumerate(records, 1):
        r = {str(k).strip().lower(): ("" if v is None else str(v).strip()) for k, v in r.items()}
        try:
            rows.append(_NewRow(
                tracking=r["tracking"], category=r["category"], qty=int(r.get("qty") or 1), price=r["price"],
                name=r.get("name", ""), courier=r.get("courier", ""), warehouse=r.get("warehouse") or "guangzhou",
                remark=r.get("remark", ""), photo=r.get("photo", "").lower() in ("1", "y", "yes", "true"),
            ))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{path}: row {n}: need tracking, category, qty, price ({exc})") from exc
    return rows


def _submit_new(rows: list[_NewRow], yes: bool, dry_run: bool) -> None:
    with _client() as client:
        infos: dict[str, Any] = {}
        parcels: dict[str, dict[str, Any]] = {}
        for row in rows:
            wh = client.find_warehouse(row.warehouse)
            if not wh.supports_add:
                raise _fail(f"{wh.name} warehouse doesn't accept new parcels right now")
            info = infos.get(wh.id) or infos.setdefault(wh.id, client.warehouse_info(wh.id))
            p = parcels.get(row.tracking)
            if p is None:
                courier = client.resolve_courier(info.couriers, row.courier or None, row.tracking)
                services = [s for s in info.services if s.get("addedServiceType") == "AddedServiceTypePhoto"] if row.photo else []
                p = parcels[row.tracking] = {"wh": wh, "courier": courier, "items": [], "remark": row.remark, "services": services}
            p["items"].append(DeclaredItem(
                category=client.find_category(row.category, info.categories),
                qty=row.qty, unit_value=dollars_to_cents(row.price), product_name=row.name,
            ))

        table = Table(title="New parcels to register")
        for col in ("Tracking", "Courier", "Warehouse", "Category", "Name", "Qty", "Unit $", "Extras"):
            table.add_column(col, justify="right" if col in ("Qty", "Unit $") else "left")
        warned = False
        for tracking, p in parcels.items():
            for n, item in enumerate(p["items"]):
                unit = f"${cents_to_dollars(item.unit_value)}"
                if item.below_minimum:
                    warned = True
                    unit = f"[yellow]{unit} < min ${cents_to_dollars(item.category.declared_min)}[/]"
                extras = ", ".join(filter(None, ["photo +$1" if p["services"] else "", p["remark"] and f"remark: {p['remark']}"]))
                first = n == 0
                table.add_row(tracking if first else "", p["courier"].label if first else "", p["wh"].name if first else "",
                              item.category.name, item.product_name, str(item.qty), unit, extras if first else "")
        console.print(table)
        if warned:
            err.print("[yellow]warning:[/] some unit values are below the category minimum.")
        if dry_run:
            console.print("[dim]dry run — nothing submitted[/]")
            return
        if not yes and not typer.confirm(f"Register {len(parcels)} parcel(s) with ezbuy?"):
            raise typer.Exit(1)
        failed = 0
        for tracking, p in parcels.items():
            try:
                msg = client.submit_new_order(p["wh"], p["courier"], tracking, p["items"], remark=p["remark"], services=p["services"])
                console.print(f"[green]✓[/] {tracking}: {msg}")
            except EzbuyError as exc:
                failed += 1
                err.print(f"[red]✗[/] {tracking}: {exc.message}")
        if failed:
            raise typer.Exit(1)
    console.print("Track them with `ezbuy orders --status all`.")


@app.command("add")
def add_cmd(
    tracking: Annotated[str, typer.Argument(help="The seller's courier tracking number.")],
    item: Annotated[list[str], typer.Option("--item", "-i", help="CATEGORY:QTY:PRICE[:NAME] (S$ per unit). Repeatable.")],
    courier: Annotated[
        str | None, typer.Option("--courier", "-c", help="sf, yto, zto, sto, jt, yunda, ems, jd, … (guessed from SF/YT/JT/JD prefixes).")
    ] = None,
    warehouse: Annotated[str, typer.Option("--warehouse", "-w", help="guangzhou | usa")] = "guangzhou",
    remark: Annotated[str, typer.Option("--remark", help="Note for the warehouse.")] = "",
    photo: Annotated[bool, typer.Option("--photo", help="Photo-taking add-on (+$1 per parcel).")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Register a new incoming parcel (tracking number + items) with an ezbuy warehouse."""
    try:
        rows = [
            _NewRow(tracking, *_parse_item_spec(spec), courier=courier or "", warehouse=warehouse, remark=remark, photo=photo)
            for spec in item
        ]
    except ValueError as exc:
        raise _fail(str(exc)) from exc
    _submit_new(rows, yes, dry_run)


@app.command("add-file")
def add_file_cmd(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="CSV or JSON file.")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Register many incoming parcels from a file.

    CSV header: tracking,courier,category,qty,price,name,remark,warehouse,photo
    (courier/name/remark/warehouse/photo optional). Rows sharing a tracking number form one parcel.
    """
    try:
        rows = _new_rows_from_file(path)
    except (ValueError, json.JSONDecodeError) as exc:
        raise _fail(str(exc)) from exc
    if not rows:
        raise _fail("no rows in file")
    _submit_new(rows, yes, dry_run)


def main() -> None:
    app()
