# ezbuy

Library + CLI for ezbuy.sg **Ship for Me**: list parcels waiting in the overseas
warehouse and declare their contents (category, quantity, unit price) — the
"Submit to ship" → declared-items step of the website.

## Setup

```bash
uv sync
uv run ezbuy --help
```

## Log in

The website's password login is guarded by a slider captcha, so the CLI borrows
your browser session from a copied cURL command:

1. Log in at <https://ezbuy.sg>.
2. DevTools (F12) → Network → filter `sg-en-web-api` → right-click any request →
   **Copy → Copy as cURL (bash)**.
3. Run any command (e.g. `ezbuy orders`) or `ezbuy auth cookie`.

When there is no saved session the CLI:

- reads the clipboard (`wl-paste` / `xclip` / `xsel` / `pbpaste`); if it holds a
  cURL command for `sg-en-web-api.ezbuy.sg`, the cookies are verified and saved;
- otherwise prints the steps above and waits: press **Enter** once you've copied
  the request, or paste the cURL command (multi-line is fine) or a bare cookie
  value straight into the prompt.

Other ways in: `wl-paste | ezbuy auth cookie`, `ezbuy auth cookie "<curl or cookie>"`,
`ezbuy auth cookie --har file.har` (HAR exported *with* sensitive data),
`EZBUY_COOKIE=...` for a one-off run, or `ezbuy auth login` (password; only works
if the server skips the captcha). The session is stored in
`~/.config/ezbuy/session.json` (mode 0600); `ezbuy auth status` checks it,
`ezbuy auth logout` deletes it.

## Use

```bash
ezbuy orders                      # parcels waiting to be submitted to ship
ezbuy orders --undeclared         # only those with nothing declared yet
ezbuy orders --status all          # full history (all years, incl. incoming parcels)
ezbuy orders --status all -s keyboard -n 20   # search order no./tracking/category/status
ezbuy orders --status all --csv history.csv  # export
ezbuy categories foundation       # find a category and its minimum S$ / unit

# declare one parcel (by order no., order id, or tracking no.)
ezbuy declare SG11700000000001 -i "Foundation:1:5.00"
ezbuy declare YT7600000000003 -i "Foundation:2:5.50:Fenty" -i "Lipstick:1:6" --dry-run

# declare many parcels at once
ezbuy declare-file items.csv
```

`items.csv`:

```csv
order,category,qty,price,name
SG11700000000001,Foundation,1,5.00,
SG11700000000002,soft toys,3,6.50,teddy bear
```

- `PRICE` is **S$ per unit**; the order total is Σ qty × price.
- `category` is a category id, exact name, or unique name fragment.
- Each command **replaces** the parcel's whole declaration — list every item.
- A preview table is shown and confirmation asked unless `-y`. Unit prices below
  the category minimum are flagged.

### Register incoming parcels

```bash
ezbuy couriers
ezbuy add SF1234567890123 -i "photo album:1:3.00" --dry-run
ezbuy add-file incoming.csv   # tracking,courier,category,qty,price,name,remark,photo
```

See `README.org` for the full guide.

### Submit to ship

```bash
ezbuy addresses                         # your pickup stations / home addresses
ezbuy ship --dry-run                    # quote: all waiting parcels, by sea, recommended address
ezbuy ship                              # same, then confirm → creates the bill
ezbuy ship SG11700000000002 YT7600000000003 -m sea -a "tampines"
```

- `--method` / `-m`: `sea` (default), `air`, `sensitive`, or an ezbuy method code.
- `--address` / `-a`: an id from `ezbuy addresses` or a unique text fragment;
  default is ezbuy's recommended address.
- Every parcel must be declared first; undeclared ones are refused.
- The result is a bill. Pay it on the website (card payment needs 3-D Secure):
  My Orders → Ship for Me → To Pay.

## Library

```python
from ezbuy import EzbuyClient, DeclaredItem, Session

with EzbuyClient(Session.load().cookies) as ez:
    for order in ez.orders():
        print(order.order_number, order.tracking_no, order.items)
    order = ez.find_order("SG11700000000001")
    ez.declare(order.id, [DeclaredItem(ez.find_category("Foundation"), qty=1, unit_value=500)])  # cents
```

## API notes (from a captured browser session)

All calls are `POST https://sg-en-web-api.ezbuy.sg/api/<service>/<Method>` with a
raw JSON body and `content-type: application/x-www-form-urlencoded`; auth is via
cookies set by `nadesico.Customer/Login`. Money is integer cents as strings.

| Step | Method | Body |
|---|---|---|
| login | `nadesico.Customer/Login` | `nicknameOrEmail`, `password`, `region`, `slider{ticket,randstr}` |
| list parcels | `ezShipOrder.OrderExpress/GetOrderListByStatus` | `{"orderStatus":"OrderListStatusSubmitToShip","offset":0,"limit":10}` |
| per warehouse | `ezShipOrder.OrderExpress/GetOrderListByWarehouse` | `{"warehouseId":"WarehouseTypeGuangzhou"}` |
| categories | `ezShipOrder.OrderPublic/GetDeclaredCategories` | `{}` |
| declare | `ezShipOrder.OrderPublic/SubmitForUpdateDeclaredInfo` | `{"items":[{"id":<orderId>,"items":[{productName,qty,category{…},declaredValue}]}]}` |
| addresses | `mirror.MyOrder/UserGetRecentDeliveryAddresses` | `{"weight":<kg>,"stationWeight":<kg>,"originCode":"SG",…}` |
| quote | `ezShipOrder.OrderExpress/ReckonFee` | `{"items":[{orderId,itemInfos:[{itemID,qty,declaredValue}]}],"checkoutInfo":{deliveryInfo,shippingMethods,elementInfo},"isSaveDeclared":false}` |
| warehouses | `ezShipOrder.OrderExpress/GetWarehouseList` / `GetWarehouseExtraInfo` | `{}` / `{"warehouseId":…}` → couriers (`companys`), add-ons, categories |
Order lists page over shipment *groups* of variable size (`offset`/`limit`), so the
client pages until `orderGroups` is empty and de-duplicates by id. Full history is
`OrderListStatusAll` with `dateGap` `DateGapLatestThreeMonth` (despite the name it goes
back years) merged with `DateGapBeforeThreeMonth`; other `dateGap` values return HTTP 400.

| register parcel | `ezShipOrder.OrderPublic/SubmitNewOrder` | `{"order":{warehouse,carrierCompany{id,name,trackingNo},addedServices,items,remark}}` |
| submit | `ezShipOrder.OrderPublic/SubmitShipmentOrders` | `{"orderIds":[…],"checkoutInfo":{…}}` → `billId`, `totalFee` (cents) |

Weight sent to the address lookup is the sum of `weightInfo.chargeWeight` (g) from
`GetOrderListByWarehouse`, in kg. Payment (`PaymentTokenization/*`,
`zhantang.PaymentProxy/ProxyTopUp`, 3-D Secure) is left to the website.

## Development

```bash
uv run pytest
```
