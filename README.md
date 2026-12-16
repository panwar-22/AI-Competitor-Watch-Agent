<<<<<<< HEAD
# AI Competitor Watch Agent

Give it 5-10 company names and a time window (24h / 7d / 30d). It finds real recent
updates, removes noise and duplicates, categorizes and summarizes them, and writes an
intelligence brief. Built one phase at a time.

## Status
- [x] Phase 1: architecture, setup, config, health endpoint, data contract
- [x] Phase 2: search + RSS collection
- [x] Phase 3: extraction + deduplication
- [x] Phase 4: LLM categorization
- [x] Phase 5: summarization + report
- [x] Watch API endpoint (SQLite persistence is not implemented)
- [x] Phase 7: local Streamlit UI
- [x] Unit, mocked LLM, and mocked API tests
- [ ] Live end-to-end run (requires outbound provider access)

## Run (backend)
    cd backend
    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    cp .env.example .env             # Windows: copy .env.example .env
    pytest -q
    uvicorn app.main:app --reload --port 8010

Open http://127.0.0.1:8010/api/health and http://127.0.0.1:8010/docs

Set `LLM_PROVIDER=gemini` and `GEMINI_API_KEY` in `backend/.env`, then POST
`/api/watch` with 5-10 company names and a `24h`, `7d`, or `30d` window. The
response includes evidence-linked updates, per-company report bullets, run
statistics, collection/analysis errors, and a review queue for undated or
provisional articles. The agent selects at most one distinct article per
company for analysis. Gemini requests run sequentially with a 10-second minimum
interval and bounded retries. On quota exhaustion, the agent switches to local,
evidence-based analysis and preserves provisional results in the review queue.

## Run (Streamlit UI)
From the repository root, in a second terminal:

    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe -m streamlit run app.py

The UI sends watch requests to the backend at `http://127.0.0.1:8010` by default.
Override this with the `COMPETITOR_WATCH_API_URL` environment variable or
Streamlit secret if needed. The
backend currently supports 7-day and 30-day UI runs; its API also accepts 24h.

## Streamlit Cloud deployment

Streamlit Cloud hosts the UI only; deploy the FastAPI backend separately at a
public HTTPS URL. In the Streamlit app's **Settings → Secrets**, set:

    COMPETITOR_WATCH_API_URL = "https://your-backend.example.com"

Set `GEMINI_API_KEY` and any selected search-provider key on the backend host,
where FastAPI runs. With `SEARCH_PROVIDER=google_news_rss` (the default), no
Tavily key is needed. If the backend host uses an outbound proxy, set
`HTTPS_PROXY` in `backend/.env` or in the backend process environment. Proxy
credentials are never returned by diagnostics. Allow outbound access from the backend host to its selected
search provider and Gemini; allow the Streamlit app to reach the backend URL.


## Local ports

From the repository root, start both services and open the UI with:

```powershell
.\run_local.ps1
```

Stop only the services launched by that script with `./stop_local.ps1`. Backend
settings are loaded from `backend/.env` regardless of the current directory.

Start the FastAPI backend on port `8010`:

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8010
```

Start Streamlit from the project root in a second terminal. The frontend defaults to `http://127.0.0.1:8010`; override it with the `COMPETITOR_WATCH_API_URL` environment variable if you choose another backend port.
=======
# AI-Competitor-Watch-Agent
>>>>>>> origin/main
