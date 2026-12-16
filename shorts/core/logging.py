"""Console logging with rich, plus one log file per job."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from rich.logging import RichHandler

LOGGER_NAME = "shorts"


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure the `shorts` logger once. DEBUG shows every FFmpeg command."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    if not any(isinstance(h, RichHandler) for h in logger.handlers):
        handler = RichHandler(rich_tracebacks=False, show_path=False, markup=False)
        handler.setLevel(logging.DEBUG if verbose else logging.INFO)
        logger.addHandler(handler)
    else:
        for h in logger.handlers:
            if isinstance(h, RichHandler):
                h.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """A child of the `shorts` logger."""
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")


@contextmanager
def job_log(job_dir: Path) -> Iterator[None]:
    """Mirror everything logged inside the block to data/jobs/<id>/job.log at DEBUG level."""
    job_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(job_dir / "job.log", encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        handler.close()
