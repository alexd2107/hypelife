# HypeLife — Orders, Dashboard & Discord Setup

You now have three pieces:

| File | Where it goes | What it does |
|------|---------------|--------------|
| `backend/` | Render (web service) | Stores orders, fires Discord, powers the dashboard |
| `products.html` | Your GitHub Pages repo (replaces the old one) | Storefront — now collects shipping info & records orders |
| `admin.html` | Your GitHub Pages repo (new file) | Password-protected orders dashboard |

The order system is **payment-agnostic** — your existing Phantom/SOL/USDC checkout is untouched; Stripe can be added later without changing any of this.

---

## 1. Deploy the backend (Render)

1. Put the contents of the `backend/` folder (`main.py`, `requirements.txt`, `render.yaml`) at the **root** of a new GitHub repo (e.g. `hypelife-backend`).
2. On Render: **New → Web Service** → connect the repo. If `render.yaml` is present, choose **New → Blueprint** instead and it fills everything in.
   - **Root directory:** leave blank (files are at the repo root)
   - **Build command:** `pip install -r requirements.txt`
   - **Start command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
3. Set **Environment Variables**:
   - `ADMIN_PASSWORD` — a strong password (this is your dashboard login).
   - `DISCORD_WEBHOOK_URL` — paste your webhook (see step 3 below).
   - `ALLOWED_ORIGINS` — `https://alexd2107.github.io`
   - `VERIFY_ONCHAIN` — `1` (verifies each Solana payment really hit your wallet).
4. Deploy. Visit `https://<your-service>.onrender.com/api/health` — you should see `{"ok": true, ...}`.

> **Important — order persistence.** By default orders live in SQLite on Render's disk, which is wiped on every restart/redeploy. For a real store, create a free Postgres database (Render, Neon, or Supabase) and set its connection string as `DATABASE_URL`. The code switches to it automatically.

## 2. Point the storefront & dashboard at the backend

In **both** `products.html` and `admin.html`, edit one line near the top of the script:

```js
const BACKEND_URL = 'https://YOUR-BACKEND.onrender.com';   // <- your Render URL, no trailing slash
```

Then commit both files to your GitHub Pages repo (`admin.html` is new; `products.html` replaces the existing one).

## 3. Discord webhook

In Discord: **Server Settings → Integrations → Webhooks → New Webhook**, pick the channel, **Copy Webhook URL**, and paste it into the `DISCORD_WEBHOOK_URL` env var on Render. You'll get a rich embed on every **paid order** and again when you mark an order **shipped**.

## 4. Card payments (Stripe)

Cards are optional — leave the keys unset and the store runs crypto-only (the card button hides itself automatically). To turn cards on:

1. Create a [Stripe account](https://dashboard.stripe.com) and finish business verification.
2. **Developers → API keys** → copy your **Secret key** (`sk_live_…`, or `sk_test_…` while testing) → set it as `STRIPE_SECRET_KEY` on Render.
3. **Developers → Webhooks → Add endpoint**:
   - URL: `https://<your-service>.onrender.com/api/stripe/webhook`
   - Event to send: **`checkout.session.completed`**
   - Save, then copy the endpoint's **Signing secret** (`whsec_…`) → set it as `STRIPE_WEBHOOK_SECRET` on Render.
4. Set `STORE_URL` to your storefront URL (so Stripe knows where to send the customer back): `https://alexd2107.github.io/hype24-7/products.html`.
5. Redeploy. The card button now appears at checkout.

### The fee, and how it's handled (New York dual pricing)
Stripe's US fee is **2.9% + 30¢** per card charge. Rather than a "card surcharge" (NY restricts how those are displayed, and debit cards can't be surcharged at all), the store uses **dual pricing**: the posted price *is* the card price, and crypto payers get a discount set by `CRYPTO_DISCOUNT_PCT` (default **3%**, which roughly offsets the fee).

- Keep `CRYPTO_DISCOUNT_PCT` **identical** in the Render env var **and** in `products.html` (top of the script).
- To bake the fee into your margins, set your Google-Sheet prices to the card price you want to post.
- This is the commonly used compliant approach, but signage/disclosure specifics are a legal question — confirm the wording with an attorney if you want to be airtight. (I'm not a lawyer.)

---

## How it flows

1. Customer adds items → checkout → **fills shipping details** → "Continue to Payment" creates a *pending* order on the backend.
2. They choose **Pay with Card** (Stripe-hosted page) **or** crypto (SOL/USDC via Phantom, at the discounted price).
3. On success the order is marked **paid** — the Stripe webhook does this for cards; the storefront's confirm call (with optional on-chain verification) does it for crypto — and **Discord is pinged**.
4. You open `admin.html`, log in, and see the order. Update status, enter a carrier + tracking number, hit **Save** (marking it *shipped* re-pings Discord), and click **Packing slip** to print.
5. The dashboard's tracking link is built automatically from the carrier + number.

## Security notes
- The dashboard authenticates by sending `ADMIN_PASSWORD` over HTTPS. Use a long, unique password. Anyone with it can see all orders.
- Never commit real secrets to the repo — they live only in Render's env vars.
- `MERCHANT_WALLET` is already set to your existing wallet; change it in both the env var and `products.html` if you ever rotate it.

## Coming later (when you're ready)
- **One-click shipping labels** — add an EasyPost/Shippo key on the backend and the dashboard's "Packing slip" button can become "Buy label" with auto-filled tracking.
- **Customer order-status page** — a public `/order/{ref}` lookup so buyers can check their own tracking.
