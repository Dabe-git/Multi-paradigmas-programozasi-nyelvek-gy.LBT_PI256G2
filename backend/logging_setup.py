"""Shared logging setup: one format for every component, with secrets masked.

Format: time, level, component name (e.g. ``backend.api``), message.
Used by the backend now and by the maintenance controller later.
"""

import logging
import re
from collections.abc import Iterable
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# user:password@ inside any URL, e.g. postgresql://user:secret@host/db.
# The password part is greedy up to the last "@", in case it contains one.
_URL_PASSWORD = re.compile(r"(?P<prefix>\w[\w+.-]*://[^:/@\s]+:)\S+(?P<at>@)")


# Secrets learned at runtime (e.g. a database password fetched from Render).
_runtime_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Mask this value in every log line from now on."""
    if value and len(value) >= 4:
        _runtime_secrets.add(value)


class MaskingFormatter(logging.Formatter):
    """Formatter that hides URL passwords and known secret values in the whole
    output line, including tracebacks."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__(LOG_FORMAT)
        self._secrets = [s for s in secrets if s]

    def format(self, record: logging.LogRecord) -> str:
        return mask_secrets(super().format(record), [*self._secrets, *_runtime_secrets])


def mask_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace URL passwords and the given secret values with ``***``."""
    text = _URL_PASSWORD.sub(r"\g<prefix>***\g<at>", text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def setup_logging(
    level: str = "INFO", secrets: Iterable[str] = (), log_file: Path | None = None
) -> None:
    """Send all log records to the console (and optionally a file) with masking.
    Safe to call repeatedly."""
    secrets = list(secrets)
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "is_tracker_handler", False):
            root.removeHandler(handler)
            handler.close()

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(MaskingFormatter(secrets))
        handler.is_tracker_handler = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level.upper())
