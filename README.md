# HypeLife — full project package

Open this folder in VS Code. Everything you need is here, split into three folders.

```
hypelife/
├── site/               →  your GitHub Pages repo (alexd2107/hype24-7)
│   ├── index.html          (UNCHANGED — same as your current landing page)
│   ├── products.html       (UPDATED — shipping form, order recording, card + crypto)
│   └── admin.html          (NEW — your password-protected orders dashboard)
│
├── backend/            →  a NEW, separate repo, deployed to Render
│   ├── main.py             (the orders API + Discord + Stripe + tracking)
│   ├── requirements.txt
│   └── render.yaml         (lets Render auto-configure the deploy)
│
├── original-backup/    →  your files BEFORE any changes (keep for rollback/compare)
│   ├── index.html
│   └── products.html
│
├── SETUP.md            →  full step-by-step deploy guide (read this)
└── README.md           →  this file
```

## The one-paragraph version

1. **Deploy `backend/` first** to Render — it gives you a URL like `https://hypelife-orders.onrender.com`. Set your secrets (admin password, Discord webhook, Stripe keys) as environment variables in Render, **never in the code**.
2. **Edit one line** in both `site/products.html` and `site/admin.html`:
   ```js
   const BACKEND_URL = 'https://YOUR-BACKEND.onrender.com';  // ← your Render URL, no trailing slash
   ```
3. **Push `site/`** to your GitHub Pages repo (replace `products.html`, add `admin.html`). Live in ~1 minute.

Full details — Render, Stripe, Discord, and the New York-compliant crypto discount — are in **SETUP.md**.

## Why two repos?
Your storefront is static files served by GitHub Pages. The backend is a running Python program that needs a server (Render) so it can store orders and hold secret keys safely. They can't live in the same place — static hosting can't run code, and secret keys must never sit in public site files.

## Rolling back
If anything goes wrong, your untouched originals are in `original-backup/`. Replacing `site/products.html` with that copy returns your store to exactly how it was.
