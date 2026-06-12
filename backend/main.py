"""
HypeLife order backend
======================
FastAPI service that records orders from the storefront, exposes a
password-protected admin API for the dashboard, fires Discord webhook
notifications, and tracks shipments. Payment-method agnostic: works with
the existing Solana (SOL/USDC) crypto checkout today, and Stripe can be
added later without touching this contract.

Run locally:
    pip install -r requirements.txt
    uvicorn main:app --reload --port 8000

Configure with environment variables (see README).
"""

import os
import json
import secrets
import string
from datetime import datetime, timezone

import httpx
import stripe
from fastapi import FastAPI, Depends, HTTPException, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import (
    create_engine, String, Integer, Float, Text, DateTime, select
)
from sqlalchemy.orm import (
    DeclarativeBase, Mapped, mapped_column, Session
)

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────
ADMIN_PASSWORD      = os.getenv("ADMIN_PASSWORD", "changeme")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
DATABASE_URL        = os.getenv("DATABASE_URL", "sqlite:///./hypelife.db")
MERCHANT_WALLET     = os.getenv("MERCHANT_WALLET", "3NwyvRqqJw8Zyf2cNpJ6aUkpwpY4ZPkf3VZEqoEDmM3x")
SOLANA_RPC          = os.getenv("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
VERIFY_ONCHAIN      = os.getenv("VERIFY_ONCHAIN", "0") == "1"
STORE_NAME          = os.getenv("STORE_NAME", "HypeLife")
ALLOWED_ORIGINS     = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS",
        "https://alexd2107.github.io,http://localhost:8000,http://127.0.0.1:5500"
    ).split(",") if o.strip()
]

# Stripe (card payments). Leave keys unset to run crypto-only.
STRIPE_SECRET_KEY     = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
# Where Stripe sends the customer back after paying / cancelling.
STORE_URL             = os.getenv("STORE_URL", "https://alexd2107.github.io/hype24-7/products.html")
# Discount given to crypto payers (the NY-compliant "dual pricing" perk).
CRYPTO_DISCOUNT_PCT   = float(os.getenv("CRYPTO_DISCOUNT_PCT", "3"))
if STRIPE_SECRET_KEY:
    stripe.api_key = STRIPE_SECRET_KEY

# SQLAlchemy needs a small tweak for SQLite + threaded servers.
_engine_kwargs = {"pool_pre_ping": True}
if DATABASE_URL.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
# Render/Heroku hand out "postgres://"; SQLAlchemy wants "postgresql://".
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

engine = create_engine(DATABASE_URL, **_engine_kwargs)


# ─────────────────────────────────────────────────────────────────────────────
# DB MODEL
# ─────────────────────────────────────────────────────────────────────────────
class Base(DeclarativeBase):
    pass


VALID_STATUSES = ["pending", "paid", "packed", "shipped", "delivered", "cancelled"]


class Order(Base):
    __tablename__ = "orders"

    id:             Mapped[int]   = mapped_column(Integer, primary_key=True)
    ref:            Mapped[str]   = mapped_column(String(20), unique=True, index=True)
    created_at:     Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at:     Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    status:         Mapped[str]   = mapped_column(String(20), default="pending")  # fulfillment
    payment_status: Mapped[str]   = mapped_column(String(20), default="unpaid")   # unpaid | paid
    payment_method: Mapped[str]   = mapped_column(String(30), default="")         # crypto_sol | crypto_usdc | stripe | manual
    payment_ref:    Mapped[str]   = mapped_column(String(120), default="")        # tx signature / stripe id
    verified:       Mapped[int]   = mapped_column(Integer, default=0)             # on-chain verified flag

    total_usd:      Mapped[float] = mapped_column(Float, default=0.0)

    customer_name:  Mapped[str]   = mapped_column(String(120), default="")
    email:          Mapped[str]   = mapped_column(String(160), default="")
    phone:          Mapped[str]   = mapped_column(String(40),  default="")
    address1:       Mapped[str]   = mapped_column(String(200), default="")
    address2:       Mapped[str]   = mapped_column(String(200), default="")
    city:           Mapped[str]   = mapped_column(String(120), default="")
    state:          Mapped[str]   = mapped_column(String(80),  default="")
    zip_code:       Mapped[str]   = mapped_column(String(20),  default="")
    country:        Mapped[str]   = mapped_column(String(80),  default="US")

    items_json:     Mapped[str]   = mapped_column(Text, default="[]")
    carrier:        Mapped[str]   = mapped_column(String(40), default="")
    tracking_number:Mapped[str]   = mapped_column(String(80), default="")
    notes:          Mapped[str]   = mapped_column(Text, default="")

    def to_dict(self):
        return {
            "id": self.id,
            "ref": self.ref,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "status": self.status,
            "payment_status": self.payment_status,
            "payment_method": self.payment_method,
            "payment_ref": self.payment_ref,
            "verified": bool(self.verified),
            "total_usd": self.total_usd,
            "customer": {
                "name": self.customer_name, "email": self.email, "phone": self.phone,
                "address1": self.address1, "address2": self.address2, "city": self.city,
                "state": self.state, "zip": self.zip_code, "country": self.country,
            },
            "items": json.loads(self.items_json or "[]"),
            "carrier": self.carrier,
            "tracking_number": self.tracking_number,
            "notes": self.notes,
        }


Base.metadata.create_all(engine)


# ─────────────────────────────────────────────────────────────────────────────
# SCHEMAS
# ─────────────────────────────────────────────────────────────────────────────
class CartItem(BaseModel):
    name: str
    size: str = ""
    qty: int = 1
    priceNum: float = 0.0
    price: str = ""


class Customer(BaseModel):
    name: str
    email: str = ""
    phone: str = ""
    address1: str
    address2: str = ""
    city: str
    state: str = ""
    zip: str
    country: str = "US"


class CreateOrderIn(BaseModel):
    items: list[CartItem]
    total_usd: float
    customer: Customer
    payment_method: str = ""  # known at checkout start (crypto_sol/crypto_usdc/stripe)


class ConfirmPaymentIn(BaseModel):
    payment_ref: str
    payment_method: str = ""


class UpdateOrderIn(BaseModel):
    status: str | None = None
    carrier: str | None = None
    tracking_number: str | None = None
    notes: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────
def make_ref() -> str:
    alpha = string.ascii_uppercase + string.digits
    return "HL-" + "".join(secrets.choice(alpha) for _ in range(6))


def require_admin(authorization: str = Header(default="")):
    """Dashboard sends `Authorization: Bearer <ADMIN_PASSWORD>`."""
    token = authorization.replace("Bearer ", "", 1).strip()
    if not token or not secrets.compare_digest(token, ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return True


def verify_solana_payment(signature: str) -> bool:
    """Best-effort: confirm the tx exists on-chain and touches the merchant
    wallet. Returns False on any uncertainty (never blocks the order)."""
    if not signature:
        return False
    try:
        payload = {
            "jsonrpc": "2.0", "id": 1, "method": "getTransaction",
            "params": [signature, {"encoding": "json", "maxSupportedTransactionVersion": 0}],
        }
        r = httpx.post(SOLANA_RPC, json=payload, timeout=12)
        data = r.json().get("result")
        if not data:
            return False
        keys = data.get("transaction", {}).get("message", {}).get("accountKeys", [])
        flat = json.dumps(keys)
        return MERCHANT_WALLET in flat and data.get("meta", {}).get("err") is None
    except Exception:
        return False


def fire_discord(order: Order, event: str):
    """event: 'new' (paid) | 'shipped'. Non-blocking; failures are swallowed."""
    if not DISCORD_WEBHOOK_URL:
        return
    c = order
    items = json.loads(c.items_json or "[]")
    item_lines = "\n".join(
        f"• {i.get('qty',1)}× {i.get('name','?')}"
        + (f" ({i.get('size')})" if i.get("size") and i.get("size") != "N/A" else "")
        for i in items
    ) or "—"
    addr = ", ".join(p for p in [c.address1, c.address2, c.city, c.state, c.zip_code, c.country] if p)

    if event == "shipped":
        title = f"📦 Order {c.ref} shipped"
        color = 0x00C2A8
        fields = [
            {"name": "Customer", "value": c.customer_name or "—", "inline": True},
            {"name": "Carrier", "value": (c.carrier or "—").upper(), "inline": True},
            {"name": "Tracking", "value": c.tracking_number or "—", "inline": False},
        ]
    else:
        if c.payment_method == "stripe":
            verified = "✅ paid via Stripe"
        elif c.verified:
            verified = "✅ verified on-chain"
        else:
            verified = "⚠️ recorded (verify on explorer)"
        title = f"🛒 New order {c.ref} — ${c.total_usd:,.2f}"
        color = 0x9945FF
        pay = (c.payment_method or "").replace("crypto_", "").upper() or "—"
        pref = c.payment_ref or ""
        ref_short = (pref[:16] + "…") if len(pref) > 18 else (pref or "—")
        fields = [
            {"name": "Customer", "value": f"{c.customer_name}\n{c.email}\n{c.phone}".strip(), "inline": True},
            {"name": "Ship to", "value": addr or "—", "inline": True},
            {"name": "Items", "value": item_lines, "inline": False},
            {"name": "Payment", "value": f"{pay} · {verified}\n`{ref_short}`", "inline": False},
        ]

    embed = {
        "title": title,
        "color": color,
        "fields": fields,
        "footer": {"text": f"{STORE_NAME} • {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}"},
    }
    try:
        httpx.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=10)
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# APP
# ─────────────────────────────────────────────────────────────────────────────
app = FastAPI(title=f"{STORE_NAME} Orders API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health():
    return {
        "ok": True, "store": STORE_NAME,
        "discord": bool(DISCORD_WEBHOOK_URL),
        "stripe": bool(STRIPE_SECRET_KEY),
        "crypto_discount_pct": CRYPTO_DISCOUNT_PCT,
    }


@app.post("/api/orders")
def create_order(body: CreateOrderIn):
    """Public: called by the storefront when the customer submits shipping
    info, BEFORE payment. Creates a pending order and returns its ref."""
    with Session(engine) as s:
        o = Order(
            ref=make_ref(),
            total_usd=round(body.total_usd, 2),
            payment_method=body.payment_method,
            customer_name=body.customer.name,
            email=body.customer.email,
            phone=body.customer.phone,
            address1=body.customer.address1,
            address2=body.customer.address2,
            city=body.customer.city,
            state=body.customer.state,
            zip_code=body.customer.zip,
            country=body.customer.country,
            items_json=json.dumps([i.model_dump() for i in body.items]),
        )
        s.add(o)
        s.commit()
        return {"ref": o.ref, "id": o.id}


@app.post("/api/orders/{ref}/confirm")
def confirm_payment(ref: str, body: ConfirmPaymentIn):
    """Public: called after the wallet payment succeeds. Marks paid and pings
    Discord. Optionally verifies the Solana tx on-chain first."""
    with Session(engine) as s:
        o = s.scalar(select(Order).where(Order.ref == ref))
        if not o:
            raise HTTPException(status_code=404, detail="Order not found")
        already_paid = o.payment_status == "paid"
        o.payment_ref = body.payment_ref
        if body.payment_method:
            o.payment_method = body.payment_method
        if VERIFY_ONCHAIN and o.payment_method.startswith("crypto"):
            o.verified = 1 if verify_solana_payment(body.payment_ref) else 0
        # Crypto buyers actually pay the discounted price — record what they paid.
        if not already_paid and o.payment_method.startswith("crypto") and CRYPTO_DISCOUNT_PCT:
            o.total_usd = round(o.total_usd * (1 - CRYPTO_DISCOUNT_PCT / 100.0), 2)
        o.payment_status = "paid"
        o.status = "paid"
        o.updated_at = datetime.now(timezone.utc)
        s.commit()
        fire_discord(o, "new")
        return o.to_dict()


@app.post("/api/orders/{ref}/checkout-session")
def create_checkout_session(ref: str):
    """Public: build a Stripe Checkout Session for an existing pending order
    and return its hosted-payment URL. Card buyers pay the posted price."""
    if not STRIPE_SECRET_KEY:
        raise HTTPException(status_code=400, detail="Card payments are not configured.")
    with Session(engine) as s:
        o = s.scalar(select(Order).where(Order.ref == ref))
        if not o:
            raise HTTPException(status_code=404, detail="Order not found")
        items = json.loads(o.items_json or "[]")
        line_items = []
        for i in items:
            unit = int(round(float(i.get("priceNum", 0)) * 100))
            if unit <= 0:
                continue
            name = i.get("name", "Item")
            if i.get("size") and i.get("size") != "N/A":
                name += f" ({i['size']})"
            line_items.append({
                "price_data": {"currency": "usd", "product_data": {"name": name[:250]}, "unit_amount": unit},
                "quantity": max(1, int(i.get("qty", 1))),
            })
        # Fallback to a single line if item prices didn't parse cleanly.
        if not line_items:
            line_items = [{
                "price_data": {"currency": "usd",
                               "product_data": {"name": f"{STORE_NAME} order {o.ref}"},
                               "unit_amount": int(round(o.total_usd * 100))},
                "quantity": 1,
            }]
        try:
            sess = stripe.checkout.Session.create(
                mode="payment",
                line_items=line_items,
                success_url=f"{STORE_URL}?paid=card&ref={o.ref}",
                cancel_url=f"{STORE_URL}?canceled=1&ref={o.ref}",
                customer_email=o.email or None,
                metadata={"order_ref": o.ref},
            )
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Stripe error: {e}")
        return {"url": sess.url, "id": sess.id}


@app.post("/api/stripe/webhook")
async def stripe_webhook(request: Request):
    """Stripe calls this when a card payment completes. Verifies the signature,
    marks the order paid, and pings Discord — mirroring the crypto confirm."""
    payload = await request.body()
    sig = request.headers.get("stripe-signature", "")
    if not STRIPE_WEBHOOK_SECRET:
        raise HTTPException(status_code=400, detail="Webhook secret not configured.")
    try:
        event = stripe.Webhook.construct_event(payload, sig, STRIPE_WEBHOOK_SECRET)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid signature")

    if event["type"] == "checkout.session.completed":
        sess = event["data"]["object"]
        ref = (sess.get("metadata") or {}).get("order_ref")
        pay_ref = sess.get("payment_intent") or sess.get("id")
        if ref:
            with Session(engine) as s:
                o = s.scalar(select(Order).where(Order.ref == ref))
                if o and o.payment_status != "paid":
                    o.payment_method = "stripe"
                    o.payment_ref = pay_ref
                    o.payment_status = "paid"
                    o.status = "paid"
                    o.verified = 1
                    o.updated_at = datetime.now(timezone.utc)
                    s.commit()
                    fire_discord(o, "new")
    return {"received": True}


@app.get("/api/orders", dependencies=[Depends(require_admin)])
def list_orders(status: str | None = Query(default=None)):
    with Session(engine) as s:
        stmt = select(Order).order_by(Order.created_at.desc())
        if status:
            stmt = stmt.where(Order.status == status)
        return [o.to_dict() for o in s.scalars(stmt).all()]


@app.get("/api/orders/{ref}", dependencies=[Depends(require_admin)])
def get_order(ref: str):
    with Session(engine) as s:
        o = s.scalar(select(Order).where(Order.ref == ref))
        if not o:
            raise HTTPException(status_code=404, detail="Order not found")
        return o.to_dict()


@app.patch("/api/orders/{ref}", dependencies=[Depends(require_admin)])
def update_order(ref: str, body: UpdateOrderIn):
    with Session(engine) as s:
        o = s.scalar(select(Order).where(Order.ref == ref))
        if not o:
            raise HTTPException(status_code=404, detail="Order not found")
        was_shipped = o.status == "shipped"
        if body.status is not None:
            if body.status not in VALID_STATUSES:
                raise HTTPException(status_code=400, detail=f"Invalid status. Use one of {VALID_STATUSES}")
            o.status = body.status
        if body.carrier is not None:
            o.carrier = body.carrier
        if body.tracking_number is not None:
            o.tracking_number = body.tracking_number
        if body.notes is not None:
            o.notes = body.notes
        o.updated_at = datetime.now(timezone.utc)
        s.commit()
        # Ping Discord the moment an order transitions into "shipped".
        if o.status == "shipped" and not was_shipped:
            fire_discord(o, "shipped")
        return o.to_dict()
