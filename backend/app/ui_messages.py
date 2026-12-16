"""Small presentation helpers shared by the Streamlit adapter and tests."""


def rate_limit_banner(diagnostics: dict) -> str | None:
    if not diagnostics.get("rate_limited"):
        return None
    provider = diagnostics.get("provider_display_name") or "Groq"
    attempted = int(diagnostics.get("requests_attempted") or 0)
    status = diagnostics.get("last_error_status") or diagnostics.get("last_error_code") or 429
    local_count = int(diagnostics.get("local_analysis_count") or 0)
    return (
        f"{provider} rate-limited after {attempted} attempted request(s) (status {status}); "
        f"{local_count} candidates analyzed locally, held for review."
    )
