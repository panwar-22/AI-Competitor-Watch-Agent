from datetime import datetime, timedelta
from enum import Enum

from pydantic import BaseModel, Field, field_validator, model_validator


class MonitoringWindow(str, Enum):
    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"

    @property
    def delta(self) -> timedelta:
        return {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}[self.value]


class Category(str, Enum):
    PRODUCT = "Product"
    PRICING = "Pricing"
    HIRING = "Hiring"
    PARTNERSHIP = "Partnership"
    FUNDING = "Funding"
    ACQUISITION = "Acquisition"
    FUNDING_MA = "Funding/M&A"
    TECHNOLOGY = "Technology"
    LEADERSHIP = "Leadership"
    LEGAL_REGULATORY = "Legal/Regulatory"
    CUSTOMER = "Customer"
    OTHER = "Other"


class Importance(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class AnalysisCategory(str, Enum):
    PRODUCT = "Product"
    PRICING = "Pricing"
    FUNDING_MA = "Funding/M&A"
    PARTNERSHIP = "Partnership"
    HIRING = "Hiring"
    LEADERSHIP = "Leadership"
    LEGAL_REGULATORY = "Legal/Regulatory"
    CUSTOMER = "Customer"
    OTHER = "Other"


class WatchRequest(BaseModel):
    """What the user sends to start a run."""
    companies: list[str] = Field(min_length=1, max_length=10)
    # Optional UI context; existing API callers can continue sending names only.
    company_profiles: dict[str, dict[str, str]] = Field(default_factory=dict)
    window: MonitoringWindow = MonitoringWindow.WEEK
    focus_areas: list[Category] = Field(default_factory=list)

    @field_validator("companies")
    @classmethod
    def clean_companies(cls, names: list[str]) -> list[str]:
        seen, cleaned = set(), []
        for name in names:
            name = " ".join(name.split())          # trim + collapse spaces
            if not name:
                continue
            if len(name) > 80:
                raise ValueError(f"Company name too long: {name[:20]}...")
            if name.lower() not in seen:           # case-insensitive de-duplication
                seen.add(name.lower())
                cleaned.append(name)
        if not 5 <= len(cleaned) <= 10:
            raise ValueError("Provide between 5 and 10 unique company names.")
        return cleaned


class RawArticle(BaseModel):
    """One search hit / feed entry, before any AI is involved."""
    company: str
    title: str
    url: str
    snippet: str = ""
    content: str | None = None           # full text, filled by the extraction stage
    source: str = ""                     # e.g. "reuters.com"
    published_at: datetime | None = None # may be unknown; the filter stage decides what to do
    search_score: float | None = Field(default=None, ge=0.0, le=1.0)
    company_domain: str | None = None
    company_industry: str | None = None
    extraction_error: str | None = None


class Update(BaseModel):
    """A cleaned, categorized, summarized update: the unit stored in the DB and shown in the report."""
    company: str
    headline: str
    description: str
    published_at: datetime | None
    source: str
    url: str
    category: Category = Category.OTHER
    importance: Importance = Importance.LOW
    summary: str = ""
    importance_reason: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    review_required: bool = False


class ReviewArticle(BaseModel):
    """Potentially useful article whose evidence needs human review."""
    company: str
    headline: str
    url: str
    source: str
    published_at: datetime | None = None
    reason: str


class WatchResult(BaseModel):
    companies: list[str]
    window: MonitoringWindow
    updates: list[Update]
    summary: list[str] = Field(default_factory=list)
    review_articles: list[ReviewArticle] = Field(default_factory=list)
    report: dict[str, list[str]]
    errors: list[str] = Field(default_factory=list)
    stats: dict[str, int | str | None] = Field(default_factory=dict)


# UI-facing brief shape, kept as a module constant rather than a Pydantic field.
BRIEF = {
    "report_date": "str",
    "window": "str",
    "companies": ["str"],
    "summary": ["str"],
    "updates": [{
        "company": "str",
        "category": "str",
        "update": "str",
        "significance": "High|Medium|Low",
        "significance_why": "str",
        "source_name": "str",
        "source_date": "str",
        "source_url": "str",
    }],
    "watchlist": ["str"],
    "diagnostics": {
        "queries": "int",
        "zero_hit": "int",
        "rejected": ["str"],
    },
}


class ArticleAnalysis(BaseModel):
    """Structured AI analysis of an extracted competitor article."""

    is_material: bool
    reason: str

    category: AnalysisCategory | None = None
    significance: Importance | None = None
    significance_why: str | None = None
    update: str | None = None
    source_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    confidence: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_analysis(self):

        if not self.is_material:
            fields = [
                self.category,
                self.significance,
                self.significance_why,
                self.update,
                self.source_date,
            ]

            if any(value is not None for value in fields):
                raise ValueError(
                    "Non-material articles must have "
                    "all analysis fields set to null; confidence is required."
                )

        else:
            required = [
                self.category,
                self.significance,
                self.significance_why,
                self.update,
                self.confidence,
            ]

            if any(value is None for value in required):
                raise ValueError(
                    "Material articles require all "
                    "analysis fields."
                )

            if not self.update.strip():
                raise ValueError("Update cannot be empty.")

            if len(self.update.split()) > 25:
                raise ValueError(
                    "Update must contain 25 words or fewer."
                )

        return self

