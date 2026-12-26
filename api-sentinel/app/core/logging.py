import logging
import sys


class CorrelationIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = "-"
        return True


def configure_logging(log_level: str) -> None:
    level = getattr(logging, log_level.upper(), logging.INFO)
    correlation_filter = CorrelationIdFilter()
    logging.basicConfig(
        level=level,
        stream=sys.stdout,
        format='{"timestamp":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","message":"%(message)s","correlation_id":"%(correlation_id)s"}',
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(correlation_filter)

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(logger_name).setLevel(level)


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)

    if not hasattr(logger, "_api_sentinel_filter_added"):
        original_make_record = logger.makeRecord

        def make_record(*args, **kwargs):
            record = original_make_record(*args, **kwargs)
            if not hasattr(record, "correlation_id"):
                record.correlation_id = "-"
            return record

        logger.makeRecord = make_record
        logger._api_sentinel_filter_added = True

    return logger
