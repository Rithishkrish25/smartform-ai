# SmartForm AI — AI-Powered Online Form & Assessment Builder

An independent, Google Forms-like platform for colleges, universities, faculty and
students. **No Google Forms API dependency** — every form is created, hosted,
shared (`/forms/<slug>`), answered and analysed inside this application.

## What works

- **Roles** — Admin (institution, departments, classes, subjects, users, audit log,
  AI limits), Faculty (build/share/analyse), Student (assigned forms, results).
- **Manual form builder** — title/description, cover image, logo, theme colour,
  sections, drag-and-drop question reorder, duplicate/delete, undo/redo, autosave,
  desktop + mobile preview. All 13 question types: short answer, paragraph,
  multiple choice, checkboxes, dropdown, linear scale, rating, date, time,
  file upload, section heading, multiple-choice grid, checkbox grid.
- **AI bulk import (USP)** — paste up to ~100 questions from ChatGPT/Word/PDF/notes.
  A local parser detects questions, options, explicit answer keys, marks and
  duplicates with **zero AI tokens**; optional AI refinement for messy text.
  Review screen: edit, change type, set correct answers, delete, select all,
  import selected. Answer keys are never guessed.
- **AI question generator** — subject/topic/unit/count/type (MCQ, true/false,
  multiple select, short/long answer, fill-in-the-blanks)/difficulty/marks/language,
  one batched structured-JSON call, preview + per-question regenerate.
- **Token optimisation** — AI only on explicit request, batch processing,
  structured JSON, cheap configurable model, input/output caps, response caching,
  per-faculty daily limits, institution monthly token quota, AI usage dashboard
  (requests, tokens, estimated cost, by feature/faculty). Manual creation and
  paste-import parsing consume **zero tokens** and work with no API key at all.
  If AI is unconfigured or fails, you get an honest error — never fake questions.
- **Publishing & student experience** — unique public link + QR code + WhatsApp
  share, no student account needed, mobile-friendly, draft autosave on device,
  one-response protection, start/end dates, response limit, collect
  name/email/register number, shuffle questions, confirmation message.
- **Quiz mode** — correct answers, marks, negative marking, auto-evaluation
  (MCQ/multiple-select/true-false, partial credit for multiple-select),
  descriptive-answer manual evaluation, score/percent/pass-fail, results
  released immediately or later (answer keys never sent to students).
- **Responses & analytics** — totals, averages, pass count, question-wise
  charts, search/filter, individual response view, CSV / Excel / PDF export.
- **Templates** (11 built-in + save your own) and a **question bank**
  (subject/unit/topic/difficulty/tags, search, reuse into forms).
- **Multi-institution** data isolation via `institution_id` on every record.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python backend/main.py        # http://localhost:8000
```

Demo accounts (change/remove before real deployment):
`admin@smartform.local / admin123` · `faculty@smartform.local / faculty123` ·
`student@smartform.local / student123`

Enable AI generation (optional): set `GEMINI_API_KEY` (default provider,
model `gemini-2.0-flash`) or `AI_PROVIDER=openai`, `AI_MODEL=gpt-4o-mini`,
`OPENAI_API_KEY`. See `.env.example`. Keys stay server-side only.

Production: `docker compose up --build` (FastAPI + PostgreSQL), set a real
`SECRET_KEY`, put it behind HTTPS, and your public form links become
`https://yourdomain.com/forms/<slug>`.

## Test

```bash
.venv/bin/python tests/test_workflows.py
```

Verifies acceptance workflows A–D end to end: manual create → publish →
student submit → scoring/responses/exports; paste import with explicit-only
answer keys; honest AI error without a key; zero AI tokens for manual work;
role permissions and templates.

## Architecture

- `backend/main.py` — FastAPI + SQLAlchemy (SQLite by default, PostgreSQL via
  `DATABASE_URL`), token auth with PBKDF2 password hashing, role-based access,
  AI provider layer (Gemini/OpenAI) with caching/quotas/usage logs.
- `frontend/index.html` — dependency-free SPA (navy/teal premium light theme)
  served by the backend; public student forms at `/forms/<slug>`.
- Tables: institutions, departments, users, classes, subjects, forms,
  form_sections, questions, responses, answers, form_templates, question_bank,
  ai_usage_logs, ai_cache, ai_provider_config, audit_logs, notifications.

## Token protection (free quota won't drain easily)

Manual creation and paste-import parsing use **0 AI tokens**. AI generation is
cache-first (identical request = 0 tokens), one batched call, output capped
(<=4000, scaled by question count), input capped (~30k chars), max 30 questions
per generation, 3 AI calls/minute/faculty, 20/day/faculty, 500k tokens/month/
institution by default — all admin-configurable. Clean paste-imports auto-skip
AI even if refinement is ticked.

## Deploy

See `DEPLOY.md` — Render blueprint (`render.yaml`, free + Postgres), Vercel
(`vercel.json`), or Docker Compose. A Next.js frontend lives in
`frontend-next/` (login, forms, public form) sharing the same REST API; the
full builder UI is in `frontend/index.html`.

## Honest limitations

- Public deployment needs your GitHub/hosting account connected.
- AI generation needs your free Gemini/OpenAI key on the server.
- At large scale add Alembic migrations and object storage for uploads.
