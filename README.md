# BlueScholar (Gradesk)

AI-assisted grading and NBA/NAAC attainment. See `HLD + LLD.md` and `AI workflow tech.md`.

- `apps/web` — Next.js static export (Cloudflare Pages)
- `services/api` — FastAPI + in-process job runner + LangGraph AI workflows (Render)
- `supabase` — Postgres schema, RLS, storage buckets, Vault
- `evals` — fixed AI eval set run in CI
