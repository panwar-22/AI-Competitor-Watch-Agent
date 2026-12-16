
import json

from app.schemas import ArticleAnalysis


def parse_analysis_response(response_text: str) -> ArticleAnalysis:
    """Parse and validate a model's structured assessment without changing its claims."""
    payload = json.loads(response_text)
    return ArticleAnalysis.model_validate(payload)
