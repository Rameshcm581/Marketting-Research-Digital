"""Logging configuration.

Log identifiers and counts only: never API keys, feedback text or evidence excerpts.
"""

import logging
from logging.handlers import RotatingFileHandler

from publishing_research.config import Settings
from publishing_research.errors import ConfigurationError

LOGGER_NAME = "publishing_research"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(settings: Settings) -> None:
    """Configure the application logger. Safe to call more than once."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if settings.log_file is not None:
        try:
            settings.log_file.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(
                    settings.log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
                )
            )
        except OSError as exc:
            raise ConfigurationError(f"Cannot open log file {settings.log_file}: {exc}") from exc

    formatter = logging.Formatter(_FORMAT)
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(settings.log_level)
