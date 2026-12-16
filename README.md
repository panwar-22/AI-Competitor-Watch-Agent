GEMINI + TAVILY / STREAMLIT CLOUD REPLACEMENTS

Copy these files into the matching locations in your repository.

Changed files:
- app.py
- backend/app/config.py
- backend/app/ai/analyzer.py
- backend/app/ai/groq_utils.py (keeps the old filename so imports remain stable)
- backend/app/reports/executive_summary.py
- backend/app/pipeline.py
- requirements.txt

Do not replace schemas.py: the migration does not require schema changes.
Keep parser.py, prompts.py, fallback_analyzer.py, search/service.py, search provider modules, and the rest of the project unchanged.

Streamlit Cloud secrets (TOML):
GEMINI_API_KEY = "your-gemini-key"
TAVILY_API_KEY = "your-tavily-key"
SEARCH_PROVIDER = "tavily"

Do not add COMPETITOR_WATCH_API_URL or GROQ_API_KEY. Do not commit API keys.

Streamlit Cloud settings: Main file path = app.py. Deploy the branch containing these changes.
The app now calls the existing backend pipeline run_watch directly in a worker thread and does not call localhost or start Uvicorn.
