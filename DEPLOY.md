# Deploy SmartForm AI (free-tier friendly)

Token safety is built in: manual forms + paste-import = 0 AI tokens, identical
AI requests are cached, output is capped, per-faculty daily (20) / per-minute (3)
and institution monthly (500k tokens) limits protect a free Gemini key.

## 1. GitHub
Push this folder to a GitHub repo (Muse can do it once GitHub is connected,
or: `git remote add origin <repo-url> && git push -u origin main`).

## 2a. Render (recommended, free, includes PostgreSQL)
Render dashboard -> New -> Blueprint -> pick the repo. `render.yaml` creates the
web service + free Postgres. Add `GEMINI_API_KEY` (free from Google AI Studio)
in Environment. Your form links: `https://smartform-ai.onrender.com/forms/<slug>`.
Note: free web services sleep when idle (first load ~30-60s).

## 2b. Vercel
Import the repo in Vercel (`vercel.json` included). Serverless filesystem is
ephemeral: set `DATABASE_URL` to an external Postgres (Neon/Supabase free tier)
and expect file uploads to need object storage at scale.

## 2c. Any VPS / Docker
`docker compose up --build -d` then put Caddy/Nginx HTTPS in front.

## After deploy (important)
1. Login as admin, change/remove demo accounts, set AI limits in AI Usage page.
2. Set a real `SECRET_KEY`. Keep `ALLOW_ADMIN_REGISTER` unset.
3. Optional email: SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS/SMTP_FROM.
