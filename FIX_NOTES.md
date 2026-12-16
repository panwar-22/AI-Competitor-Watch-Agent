# Competitor Watch hotfix

## What was fixed

- Gemini HTTP 429 is now treated as a run-level circuit breaker, not as a separate provider failure for every article waiting in the queue.
- Articles skipped after the first quota response remain in the review queue with an explicit retry-after-quota message.
- Diagnostics now count the actual provider failure rather than inflating the count with requests intentionally skipped after the limit was reached.
- The original behavior of not claiming that a rate-limited run found no news is preserved.

## Why a 429 can still occur

The application cannot override the Gemini project's RPM, TPM, daily request, billing, or model-availability limits. The configured four-second interval targets 15 requests/minute, but the project's actual quota may be lower or another application may be using the same project. Check the model-specific quota and usage for the API key's Google AI Studio project. Reduce `MAX_ARTICLES_PER_COMPANY` or increase `GEMINI_MIN_REQUEST_INTERVAL_SECONDS` if the project has a lower RPM limit.

## Security

The uploaded archive contained a populated `backend/.env` with a Gemini API key. This hotfix archive deliberately excludes `.env` and all virtual environments. Revoke/rotate that exposed key in Google AI Studio, then put the replacement in your local `backend/.env`. Do not commit or share that file.

## Validation

Python syntax compilation passed for the backend application, tests, and Streamlit entry point. The full pytest suite was not run in this environment because the Google Gen AI and Streamlit runtime packages are not installed here.
