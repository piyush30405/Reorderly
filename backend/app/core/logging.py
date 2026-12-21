"""Logging configuration."""

import logging
import sys


def configure_logging(level: str) -> None:
    """Configure root logging once. Never log credentials or full database URLs."""
    root = logging.getLogger()
    if getattr(root, "_reorderly_configured", False):
        root.setLevel(level.upper())
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    )
    root.handlers = [handler]
    root.setLevel(level.upper())
    root._reorderly_configured = True  # type: ignore[attr-defined]
