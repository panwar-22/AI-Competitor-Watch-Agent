"""Build short, source-linked company reports from validated updates."""
from app.schemas import Update


def _words(text: str) -> str:
    words = text.split()
    # Reserve room for category, significance, date and source link within 25 words.
    return " ".join(words[:15])


def generate_report(companies: list[str], updates: list[Update]) -> dict[str, list[str]]:
    report: dict[str, list[str]] = {company: [] for company in companies}
    for item in updates:
        date = item.published_at.date().isoformat() if item.published_at else "Date unverified"
        body = _words(item.summary or item.headline)
        category = getattr(item.category, "value", item.category)
        importance = getattr(item.importance, "value", item.importance)
        bullet = f"[{category}; {importance}; {date}] {body} ([source]({item.url}))"
        report.setdefault(item.company, []).append(bullet)
    return report
