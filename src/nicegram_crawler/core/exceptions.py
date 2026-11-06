"""Domain exceptions with stable, actionable error categories."""


class CrawlerError(Exception):
    """Base class for expected application failures."""


class CrawlError(CrawlerError):
    """A crawl operation failed."""


class SourceError(CrawlerError):
    """A source could not be read or validated."""


class SnapshotError(CrawlerError):
    """Snapshot persistence or integrity verification failed."""


class ChangeDetectionError(CrawlerError):
    """Change comparison failed."""


class AIProviderError(CrawlerError):
    """An AI provider request failed or returned an unusable response."""


class EvidenceValidationError(CrawlerError):
    """An analysis claim cannot be traced to valid evidence."""


class NotificationError(CrawlerError):
    """A notification could not be formatted or delivered."""


class DatabaseError(CrawlerError):
    """A database operation failed."""


class PipelineBusyError(CrawlerError):
    """Another automatic pipeline worker currently holds the database lease."""
