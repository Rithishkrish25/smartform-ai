# SmartForm AI — Next.js frontend
Real Next.js (App Router) frontend talking to the FastAPI backend:
login, form list/create, public student form at /forms/[slug].
The full builder UI currently lives in ../frontend/index.html (served by the
backend); port builder screens here incrementally — the REST API is shared.
Run: NEXT_PUBLIC_API_URL=http://localhost:8000 npm install && npm run dev
