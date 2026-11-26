"""Controlled vocabularies. SQL CHECK constraints must list the same values."""

from enum import StrEnum


class ProductCategory(StrEnum):
    COLORING_BOOK = "coloring_book"
    CHILDRENS_ACTIVITY_BOOK = "childrens_activity_book"
    EDUCATIONAL_EBOOK = "educational_ebook"
    ADULT_COLORING_BOOK = "adult_coloring_book"
    PRINTABLE_DIGITAL_PRODUCT = "printable_digital_product"


class ProductFormat(StrEnum):
    PAPERBACK = "paperback"
    HARDCOVER = "hardcover"
    SPIRAL_BOUND = "spiral_bound"
    EBOOK_EPUB = "ebook_epub"
    EBOOK_PDF = "ebook_pdf"
    PRINTABLE_PDF = "printable_pdf"
    DIGITAL_BUNDLE = "digital_bundle"


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class SourceType(StrEnum):
    WEB_PAGE = "web_page"
    PUBLIC_REPORT = "public_report"
    GOOGLE_TRENDS_EXPORT = "google_trends_export"
    DATA_PROVIDER = "data_provider"
    AUTHORISED_API = "authorised_api"
    USER_OBSERVATION = "user_observation"
    SURVEY = "survey"
    CUSTOMER_FEEDBACK = "customer_feedback"


class CollectionMethod(StrEnum):
    MANUAL_ENTRY = "manual_entry"
    FILE_IMPORT = "file_import"
    API = "api"
    LLM_WEB_SEARCH = "llm_web_search"
    SAMPLE_DATA = "sample_data"


class LlmUsePermission(StrEnum):
    UNKNOWN = "unknown"
    ALLOWED = "allowed"
    PROHIBITED = "prohibited"


class EvidenceClassification(StrEnum):
    """How an evidence record was obtained. Assumptions are deliberately not evidence."""

    OBSERVED = "observed"  # directly seen and recorded
    REPORTED = "reported"  # a third party's claim
    ESTIMATE = "estimate"  # derived; requires a method note


class KeywordOrigin(StrEnum):
    """How a keyword first entered a project."""

    USER_ENTERED = "user_entered"
    RULE_GENERATED = "rule_generated"
    LLM_GENERATED = "llm_generated"  # reserved: nothing creates it yet
    IMPORTED = "imported"


class KeywordTier(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    LONG_TAIL = "long_tail"


class SearchIntent(StrEnum):
    INFORMATIONAL = "informational"
    COMMERCIAL = "commercial"
    TRANSACTIONAL = "transactional"
    NAVIGATIONAL = "navigational"
    UNCLASSIFIED = "unclassified"


class MetricKind(StrEnum):
    SEARCH_VOLUME = "search_volume"
    RELATIVE_INTEREST = "relative_interest"  # an index, never a number of searches


class IdeaType(StrEnum):
    RELATED_PRODUCT = "related_product"
    SEASONAL_OPPORTUNITY = "seasonal_opportunity"


class ResearchAgent(StrEnum):
    KEYWORD_RESEARCH = "keyword_research"
    KEYWORD_METRICS_IMPORT = "keyword_metrics_import"
    GOOGLE_TRENDS_IMPORT = "google_trends_import"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ImportType(StrEnum):
    KEYWORD_METRICS = "keyword_metrics"
    GOOGLE_TRENDS = "google_trends"
