# Learnings

## Environment & Config
- ezbuy API: `POST https://sg-en-web-api.ezbuy.sg/api/<svc>/<Method>`, raw JSON body but `content-type: application/x-www-form-urlencoded`. Errors come back HTTP 200 with `result.result=false` / `result.code!="CodeOk"` / top-level `result:false`.
- Auth is cookies set by Login (Chrome's sanitized HAR export strips them). Login needs a Tencent slider captcha ticket → CLI gets the session from a DevTools "Copy as cURL (bash)" in the clipboard or pasted at the prompt (`ezbuy auth cookie`, also auto-triggered when no session).
- `GetDeclaredCategories` is public (no login) — safe for live smoke tests.
- Session cookie is `65_customer`; its value contains a comma so browsers send it double-quoted (`65_customer="…"`) — keep the quotes intact when parsing cURL, or the server says "please login". A cURL of the Login request itself has only guest cookies (session arrives via Set-Cookie).

## Business Context
- Money fields are integer cents as strings; item `declaredValue` is per unit (order total = Σ qty×value).
- `SubmitForUpdateDeclaredInfo` replaces an order's whole item list; an immediate identical resubmit returns `{"result":false,"msg":"Request has been submitted."}`.
- Submit-to-ship: ReckonFee ×2 (bare → elementInfo; empty deliveryInfo → allowed shippingMethods) → ReckonFee with station + method → SubmitShipmentOrders → billId; payment is card + 3DS in browser, so the CLI stops at the bill. Sea = methodCode `OceanShipping`, id 2.
- Register incoming parcel: `SubmitNewOrder` with Chinese courier names/ids from `GetWarehouseExtraInfo.companys`; duplicate tracking → `{"result":false,"msg":"Order with the same tracking number cannot be submitted twice."}`. Incoming parcels only appear under `OrderListStatusAll` (needs `dateGap`).
- Order list paging: `offset`/`limit` count shipment groups of variable size — page until `orderGroups` is empty and dedupe by id. Full history = `DateGapLatestThreeMonth` (despite the name, goes back years) ∪ `DateGapBeforeThreeMonth`; other dateGap values → HTTP 400. ~601 parcels since 2020 (Dec 2026).

## Codebase Conventions
- Tests replay synthetic payloads via `httpx.MockTransport`; never commit `*.har` (contains plaintext password).
