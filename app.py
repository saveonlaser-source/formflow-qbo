import os
import time
import base64
import json
import urllib.parse
import requests

from typing import Optional, Literal, Dict, List

from fastapi import FastAPI, Request, HTTPException, Body
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware

from itsdangerous import URLSafeSerializer
from dotenv import load_dotenv
from pydantic import BaseModel, EmailStr, Field

from sheets_relay import router as sheets_router


# =========================
# Models
# =========================

class Address(BaseModel):
    line1: Optional[str] = None
    line2: Optional[str] = None
    line3: Optional[str] = None
    city: Optional[str] = None
    region: Optional[str] = Field(None)
    postal_code: Optional[str] = None
    country: Optional[str] = None

    class Config:
        extra = "ignore"

    def to_qbo(self):
        if not any([self.line1, self.city, self.region, self.postal_code, self.country, self.line2, self.line3]):
            return None
        d = {}
        if self.line1: d["Line1"] = self.line1
        if self.line2: d["Line2"] = self.line2
        if self.line3: d["Line3"] = self.line3
        if self.city: d["City"] = self.city
        if self.region: d["CountrySubDivisionCode"] = self.region
        if self.postal_code: d["PostalCode"] = self.postal_code
        if self.country: d["Country"] = self.country
        return d


class AttachmentIn(BaseModel):
    filename: Optional[str] = None
    content_type: Optional[str] = None
    base64: str
    kind: Optional[str] = None

    class Config:
        extra = "ignore"


class FormflowCustomer(BaseModel):
    first_name: str
    last_name: str
    email: EmailStr
    company: Optional[str] = None
    phone: Optional[str] = None
    mobile: Optional[str] = None
    website: Optional[str] = None

    billing_address: Optional[Address] = None
    shipping_address: Optional[Address] = None
    notes: Optional[str] = None

    preferred_delivery_method: Optional[Literal["Email", "Print", "None"]] = None
    currency: Optional[str] = "USD"
    taxable: Optional[bool] = True
    resale_number: Optional[str] = None
    sales_term_name: Optional[str] = None
    payment_method_name: Optional[str] = None

    custom_fields: Optional[Dict[str, str]] = None
    attachments: Optional[List[AttachmentIn]] = None

    class Config:
        extra = "ignore"


# =========================
# Env / Globals
# =========================

load_dotenv()

CLIENT_ID = os.environ["INTUIT_CLIENT_ID"]
CLIENT_SECRET = os.environ["INTUIT_CLIENT_SECRET"]
REDIRECT_URI = os.environ.get("INTUIT_REDIRECT_URI", "http://localhost:8000/oauth/callback")
INTUIT_ENV = os.getenv("INTUIT_ENV", "sandbox").lower()

AUTH_BASE = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
QBO_BASE = (
    "https://sandbox-quickbooks.api.intuit.com/v3/company"
    if INTUIT_ENV == "sandbox"
    else "https://quickbooks.api.intuit.com/v3/company"
)
PAYMENTS_BASE = (
    "https://sandbox.api.intuit.com/quickbooks/v4/payments"
    if INTUIT_ENV == "sandbox"
    else "https://api.intuit.com/quickbooks/v4/payments"
)

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

TOKENS_PATH = os.getenv("TOKENS_PATH", "tokens.json")
TOKENS: dict = {}


# =========================
# App + Middleware
# =========================

app = FastAPI()
app.include_router(sheets_router)

# CORS — allow only your Elementor site(s)
ALLOWED_ORIGINS = [
    "https://saveonlaser.ca",
    "https://www.saveonlaser.ca",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],  # includes Authorization, Content-Type, etc.
)

templates = Jinja2Templates(directory="templates")
SER = URLSafeSerializer(os.environ.get("SESSION_SECRET", "dev"))


# =========================
# Token helpers
# =========================

def load_tokens():
    global TOKENS
    if os.path.exists(TOKENS_PATH):
        try:
            with open(TOKENS_PATH, "r") as f:
                TOKENS.update(json.load(f))
        except Exception:
            pass


def save_tokens():
    with open(TOKENS_PATH, "w") as f:
        json.dump(TOKENS, f)


load_tokens()


def auth_header_basic():
    raw = f"{CLIENT_ID}:{CLIENT_SECRET}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


def refresh_if_needed(realm_id: str):
    info = TOKENS.get(realm_id)
    if not info:
        raise HTTPException(401, "Not connected to QuickBooks")
    if info.get("exp", 0) > time.time() + 60:
        return info["access_token"]

    data = {"grant_type": "refresh_token", "refresh_token": info["refresh_token"]}
    r = requests.post(TOKEN_URL, data=data, headers=auth_header_basic())
    if r.status_code != 200:
        raise HTTPException(401, f"Token refresh failed: {r.status_code} {r.text}")
    payload = r.json()

    info["access_token"] = payload["access_token"]
    if "refresh_token" in payload:
        info["refresh_token"] = payload["refresh_token"]
    info["exp"] = int(time.time()) + payload.get("expires_in", 3600)

    TOKENS[realm_id] = info
    save_tokens()
    return info["access_token"]


def get_realm_and_token():
    load_tokens()
    if not TOKENS:
        raise HTTPException(401, "Not connected to QuickBooks")
    realm_id = next(iter(TOKENS.keys()))
    access_token = refresh_if_needed(realm_id)
    return realm_id, access_token


# =========================
# QBO helpers
# =========================

def qbo_sql_literal(s: str) -> str:
    return s.replace("'", "''")


def qbo_query(realm_id, access_token, sql):
    url = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(sql)}"
    return requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})


def qbo_lookup_name(realm_id, access_token, entity, name):
    lit = qbo_sql_literal(name)
    r = qbo_query(realm_id, access_token, f"select * from {entity} where Name = '{lit}'")
    if r.status_code != 200:
        return None
    arr = (r.json().get("QueryResponse") or {}).get(entity, [])
    return arr[0] if arr else None


def build_customer_body(data: FormflowCustomer):
    display = data.company or f"{data.first_name} {data.last_name}"
    body = {
        "DisplayName": display,
        "GivenName": data.first_name[:25],
        "FamilyName": data.last_name[:25],
        "PrimaryEmailAddr": {"Address": str(data.email)},
    }
    if data.company: body["CompanyName"] = data.company
    if data.phone: body["PrimaryPhone"] = {"FreeFormNumber": data.phone}
    if data.mobile: body["Mobile"] = {"FreeFormNumber": data.mobile}
    if data.website: body["WebAddr"] = {"URI": data.website}
    if data.billing_address:
        ba = data.billing_address.to_qbo()
        if ba: body["BillAddr"] = ba
    if data.shipping_address:
        sa = data.shipping_address.to_qbo()
        if sa: body["ShipAddr"] = sa
    if data.notes: body["Notes"] = data.notes[:1000]
    if data.preferred_delivery_method:
        body["PreferredDeliveryMethod"] = data.preferred_delivery_method
    if data.taxable is not None:
        body["Taxable"] = bool(data.taxable)
    if data.resale_number:
        body["ResaleNum"] = data.resale_number

    if data.custom_fields:
        cf_list = []
        for k, v in data.custom_fields.items():
            if not v:
                continue
            cf_list.append({
                "DefinitionId": "1",  # map first custom field
                "Name": k,
                "Type": "StringType",
                "StringValue": str(v)[:100],
            })
            break  # only push one unless you map multiple DefinitionIds
        if cf_list:
            body["CustomField"] = cf_list
    return body


def ensure_terms_and_payment_refs(realm_id, access_token, body, sales_term_name, payment_method_name):
    if sales_term_name:
        t = qbo_lookup_name(realm_id, access_token, "Term", sales_term_name)
        if t:
            body["SalesTermRef"] = {"value": t["Id"]}
    if payment_method_name:
        pm = qbo_lookup_name(realm_id, access_token, "PaymentMethod", payment_method_name)
        if pm:
            body["PaymentMethodRef"] = {"value": pm["Id"]}


def find_customer_by_email(realm_id, access_token, email):
    el = qbo_sql_literal(email)
    r = qbo_query(realm_id, access_token, f"select Id, DisplayName, PrimaryEmailAddr from Customer where PrimaryEmailAddr = '{el}'")
    if r.status_code != 200:
        return None
    qs = (r.json().get("QueryResponse") or {}).get("Customer", [])
    return qs[0] if qs else None


def create_customer(realm_id, access_token, body):
    url = f"{QBO_BASE}/{realm_id}/customer?minorversion=75"
    return requests.post(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json=body,
    )


def qbo_upload_attachment(realm_id: str, access_token: str, customer_id: str, att: AttachmentIn):
    """
    Upload a file and attach it to a Customer via the v3 /upload endpoint.
    """
    url = f"{QBO_BASE}/{realm_id}/upload?minorversion=75"
    metadata = {
        "AttachableRef": [
            {"EntityRef": {"Type": "Customer", "value": str(customer_id)}}
        ],
        "Note": (att.kind or "attachment"),
        "FileName": att.filename or "upload",
    }
    try:
        raw = base64.b64decode(att.base64)
    except Exception:
        raise HTTPException(400, "Invalid base64 in attachment")

    files = {
        "file_metadata_01": ("metadata.json", json.dumps(metadata), "application/json"),
        "file_content_01": (att.filename or "upload", raw, att.content_type or "application/octet-stream"),
    }
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        files=files,
    )
    try:
        j = r.json()
    except Exception:
        j = {"raw": r.text[:1200]}
    if r.status_code != 200:
        return {"ok": False, "status": r.status_code, "error": j}
    refs = []
    for item in (j.get("AttachableResponse") or []):
        a = item.get("Attachable")
        if a and a.get("Id"):
            refs.append({"id": a["Id"], "fileName": a.get("FileName")})
    return {"ok": True, "refs": refs}


# =========================
# Routes
# =========================

@app.get("/health")
def health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse(
        '<h3>Formflow → QuickBooks Onboarding Service</h3><p><a href="/oauth/start">Connect to QuickBooks</a></p>'
    )


@app.get("/oauth/start")
def oauth_start():
    scope = "com.intuit.quickbooks.accounting com.intuit.quickbooks.payment"
    url = (
        f"{AUTH_BASE}"
        f"?client_id={CLIENT_ID}"
        f"&redirect_uri={requests.utils.quote(REDIRECT_URI, safe='')}"
        f"&response_type=code"
        f"&scope={requests.utils.quote(scope)}"
        f"&state={int(time.time())}"
    )
    return RedirectResponse(url)


@app.get("/oauth/callback")
def oauth_callback(code: Optional[str] = None, realmId: Optional[str] = None, state: Optional[str] = None):
    if not code or not realmId:
        raise HTTPException(400, "Missing code or realmId")
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}
    r = requests.post(TOKEN_URL, data=data, headers=auth_header_basic())
    if r.status_code != 200:
        return PlainTextResponse(f"Token exchange failed: {r.status_code} {r.text}", status_code=500)
    payload = r.json()
    TOKENS[realmId] = {
        "access_token": payload["access_token"],
        "refresh_token": payload["refresh_token"],
        "exp": int(time.time()) + payload.get("expires_in", 3600),
    }
    save_tokens()
    return HTMLResponse(f"Connected to realm {realmId}. You can close this window.")


@app.get("/oauth/status")
def oauth_status():
    load_tokens()
    return {"realms": list(TOKENS.keys())}


@app.get("/oauth/debug")
def oauth_debug():
    def mask(v):
        return v[:8] + "***" + v[-4:] if isinstance(v, str) and len(v) > 12 else v

    out = {}
    for r, t in TOKENS.items():
        if isinstance(t, dict):
            out[r] = {k: (mask(v) if k in ("access_token", "refresh_token") else v) for k, v in t.items()}
    return {
        "env": INTUIT_ENV,
        "qbo_base": QBO_BASE,
        "payments_base": PAYMENTS_BASE,
        "realms": list(TOKENS.keys()),
        "token_meta": out,
    }


@app.get("/diag/echo")
def diag_echo():
    realm_id = next(iter(TOKENS.keys())) if TOKENS else None
    return {"env": INTUIT_ENV, "QBO_BASE": QBO_BASE, "PAYMENTS_BASE": PAYMENTS_BASE, "realm": realm_id}


@app.get("/diag/companyinfo")
def diag_companyinfo():
    realm_id, access_token = get_realm_and_token()
    url = f"{QBO_BASE}/{realm_id}/companyinfo/{realm_id}?minorversion=75"
    r = requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    return {"status": r.status_code, "text": r.text[:1000]}


@app.post("/api/customers/create")
def create_customer_from_formflow(payload: FormflowCustomer, return_url: Optional[str] = None):
    realm_id, access_token = get_realm_and_token()

    # Upsert by email
    existing = find_customer_by_email(realm_id, access_token, str(payload.email))
    created = False
    if existing:
        cid = existing["Id"]
    else:
        body = build_customer_body(payload)
        ensure_terms_and_payment_refs(realm_id, access_token, body, payload.sales_term_name, payload.payment_method_name)
        r = create_customer(realm_id, access_token, body)
        try:
            j = r.json()
        except Exception:
            raise HTTPException(status_code=502, detail=f"QBO response: {r.text[:600]}")
        if r.status_code != 200:
            raise HTTPException(status_code=400, detail=j)
        cid = j["Customer"]["Id"]
        created = True

    # Optional: upload attachments if provided
    uploaded_refs = []
    if payload.attachments:
        for att in payload.attachments:
            res = qbo_upload_attachment(realm_id, access_token, cid, att)
            uploaded_refs.append(res)

    sid = SER.dumps({"cid": cid, "ts": int(time.time())})
    add_card_url = f"{PUBLIC_BASE_URL}/add-card?cid={cid}&sid={sid}"
    if return_url:
        add_card_url += f"&return={urllib.parse.quote(return_url, safe='')}"
    return {
        "qboCustomerId": cid,
        "addCardUrl": add_card_url,
        "created": created,
        "attachments": uploaded_refs,
    }


@app.post("/api/onboarding/start")
def onboarding_start(payload: dict = Body(...)):
    fc = FormflowCustomer(
        first_name=payload.get("first_name") or "",
        last_name=payload.get("last_name") or "",
        email=payload.get("email"),
        company=payload.get("company"),
        phone=payload.get("phone"),
        billing_address=Address(
            line1=payload.get("address1"),
            city=payload.get("city"),
            region=payload.get("state"),
            postal_code=payload.get("postal_code"),
            country=payload.get("country") or "US",
        ) if payload.get("address1") else None
    )
    return create_customer_from_formflow(fc, return_url=payload.get("return_url"))


@app.get("/add-card", response_class=HTMLResponse)
def add_card(request: Request, cid: str, sid: str, return_: Optional[str] = None):
    try:
        data = SER.loads(sid)
        assert data["cid"] == cid
    except Exception:
        raise HTTPException(400, "Bad session")
    return templates.TemplateResponse(
        "add_card.html", {"request": request, "cid": cid, "sid": sid, "return_url": return_}
    )


@app.post("/api/payments/vault")
def payments_vault(payload: dict = Body(...)):
    realm_id, access_token = get_realm_and_token()
    try:
        data = SER.loads(payload.get("sid"))
        assert data["cid"] == payload.get("cid")
    except Exception:
        raise HTTPException(400, "Bad session")

    card_body = {
        "number": {"token": payload["token"]},
        "expMonth": int(payload["expMonth"]),
        "expYear": int(payload["expYear"]),
        "name": payload.get("name") or "",
        "customer": {"id": payload["cid"]},
    }
    r = requests.post(
        f"{PAYMENTS_BASE}/cards",
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        json=card_body,
    )
    if r.status_code not in (200, 201):
        raise HTTPException(502, f"Payments vault failed: {r.status_code} {r.text}")
    card = r.json()
    return {
        "paymentMethodId": card.get("id") or (card.get("card") or {}).get("id"),
        "brand": card.get("brand") or (card.get("card") or {}).get("brand") or "",
        "last4": card.get("last4") or (card.get("card") or {}).get("last4") or "",
        "expMonth": card.get("expMonth") or (card.get("card") or {}).get("expMonth"),
        "expYear": card.get("expYear") or (card.get("card") or {}).get("expYear"),
    }


@app.get("/diag/find_customer")
def diag_find_customer(email: str):
    realm_id, access_token = get_realm_and_token()
    q = f"select Id, DisplayName, PrimaryEmailAddr from Customer where PrimaryEmailAddr = '{qbo_sql_literal(email)}'"
    url = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(q)}"
    r = requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    return {"status": r.status_code, "text": r.text[:1200]}


@app.get("/diag/find_or_create_item")
def find_or_create_item(name: str = "Services"):
    realm_id, access_token = get_realm_and_token()
    q = f"select Id, Name from Item where Name = '{qbo_sql_literal(name)}'"
    url = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(q)}"
    r = requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    if r.status_code != 200:
        return {"status": r.status_code, "text": r.text[:1200]}
    data = r.json()
    items = (data.get("QueryResponse") or {}).get("Item") or []
    if items:
        it = items[0]
        return {"status": 200, "itemId": it["Id"], "name": it["Name"]}

    # create if not exists
    q2 = "select Id, Name from Account where AccountType='Income' order by Id"
    u2 = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(q2)}"
    r2 = requests.get(u2, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    if r2.status_code != 200:
        return {"status": r2.status_code, "text": r2.text[:1200]}
    accs = (r2.json().get("QueryResponse") or {}).get("Account") or []
    if not accs:
        return {"status": 404, "text": "No income account found"}
    income = accs[0]["Id"]
    body = {"Name": name, "Type": "Service", "IncomeAccountRef": {"value": income}}
    u3 = f"{QBO_BASE}/{realm_id}/item?minorversion=75"
    r3 = requests.post(
        u3,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json", "Content-Type": "application/json"},
        json=body,
    )
    try:
        j = r3.json()
    except Exception:
        j = {"raw": r3.text[:1200]}
    if r3.status_code == 200:
        return {"status": 200, "itemId": j["Item"]["Id"], "name": j["Item"]["Name"]}
    return {"status": r3.status_code, "text": j}


@app.get("/diag/create_invoice")
def diag_create_invoice(cid: str, amount: float = 25.00, item_name: str = "Services"):
    realm_id, access_token = get_realm_and_token()
    q = f"select Id, Name from Item where Name = '{qbo_sql_literal(item_name)}'"
    url = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(q)}"
    rq = requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    if rq.status_code != 200:
        raise HTTPException(status_code=500, detail=rq.text)
    items = (rq.json().get("QueryResponse") or {}).get("Item") or []
    if not items:
        # fallback: try to create item
        rfi = requests.get(f"http://localhost:8000/diag/find_or_create_item?name={urllib.parse.quote(item_name)}")
        if rfi.status_code != 200:
            raise HTTPException(status_code=rfi.status_code, detail=rfi.text)
        item_id = rfi.json()["itemId"]
    else:
        item_id = items[0]["Id"]

    body = {
        "CustomerRef": {"value": cid},
        "Line": [{
            "DetailType": "SalesItemLineDetail",
            "Amount": float(amount),
            "SalesItemLineDetail": {"ItemRef": {"value": item_id}},
        }],
    }
    inv_url = f"{QBO_BASE}/{realm_id}/invoice?minorversion=75"
    ri = requests.post(
        inv_url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json", "Content-Type": "application/json"},
        json=body,
    )
    try:
        j = ri.json()
    except Exception:
        j = {"raw": ri.text[:1200]}
    if ri.status_code == 200:
        inv = j["Invoice"]
        return {"status": 200, "invoiceId": inv["Id"], "docNumber": inv.get("DocNumber"), "totalAmt": inv.get("TotalAmt")}
    return PlainTextResponse(json.dumps({"status": ri.status_code, "text": j}), media_type="application/json")


@app.get("/diag/list_attachments")
def diag_list_attachments(cid: str):
    """List Attachable rows linked to a given Customer Id."""
    realm_id, access_token = get_realm_and_token()
    q = f"select Id, FileName, Note, Size from Attachable where AttachableRef.EntityRef.Id = '{qbo_sql_literal(cid)}'"
    url = f"{QBO_BASE}/{realm_id}/query?minorversion=75&query={urllib.parse.quote(q)}"
    r = requests.get(url, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    return {"status": r.status_code, "text": r.text[:2000]}


# Optional ngrok header middleware
try:
    from ngrok_mw import NgrokHeader
    app.add_middleware(NgrokHeader)
except Exception:
    pass
