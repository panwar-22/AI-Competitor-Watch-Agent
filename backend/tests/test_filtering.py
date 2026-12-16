
from datetime import datetime, timezone

from app.filtering import (
    is_relevant,
    is_within_window,
    filter_articles
)
from app.schemas import WatchRequest, RawArticle, MonitoringWindow


def test_whole_word_matching():
    article = RawArticle(
        company="Apple",
        title="Apple launches a new AI product",
        url="https://example.com/apple",
    )

    assert is_relevant(article) is True

    article.title = "Pineapple launches a new product"

    assert is_relevant(article) is False


def test_date_filtering():
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)

    request = WatchRequest(
        companies=[
            "Apple", "Microsoft", "Google",
            "OpenAI", "NVIDIA"
        ],
        window=MonitoringWindow.WEEK
    )

    recent = RawArticle(
        company="Apple",
        title="Apple launches new AI technology",
        url="https://example.com",
        published_at=datetime(
            2026, 12, 12, tzinfo=timezone.utc
        )
    )

    old = RawArticle(
        company="Apple",
        title="Apple announces new technology",
        url="https://example.com/old",
        published_at=datetime(
            2026, 11, 1, tzinfo=timezone.utc
        )
    )

    undated = RawArticle(
        company="Apple",
        title="Apple announces an update",
        url="https://example.com/undated"
    )

    result = filter_articles(
        [recent, old, undated],
        request,
        now
    )

    assert len(result) == 2
    assert recent in result
    assert undated in result
    assert old not in result
