from __future__ import annotations

import logging
import logging.handlers
import os
import time
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


# These run for days side by side. Windows can't rename a file another process has open, so sharing one log
# meant it could never roll over: each has its own. One-off commands share orchestrator.log.
OWN_LOG = {"watch": "watch.log", "review": "review.log"}
ROLLOVER_RETRY_S = 60.0


def log_name(command: str = "") -> str:
    return OWN_LOG.get(command, "orchestrator.log")


class SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Keeps writing to a full log that another process has open, and tries to roll it over again later.
    The standard handler loses the message and shifts the older logs away on every try."""

    _retry_at = 0.0

    def shouldRollover(self, record: logging.LogRecord) -> int:
        return 0 if time.monotonic() < self._retry_at else super().shouldRollover(record)

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        probe = f"{self.baseFilename}.rolling"
        try:
            os.rename(self.baseFilename, probe)
            os.rename(probe, self.baseFilename)
        except OSError:
            self._retry_at = time.monotonic() + ROLLOVER_RETRY_S
            self.stream = self._open()
            return
        super().doRollover()


def setup_logging(log_dir: Path, *, command: str = "", verbose: bool = False) -> None:
    """Rotating file log (always DEBUG) plus a console log (INFO, or DEBUG with --verbose)."""
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    file_handler = SafeRotatingFileHandler(
        log_dir / log_name(command), maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(FORMAT))
    root.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(console)

    # Third-party libraries are chatty at DEBUG; keep them to warnings.
    for noisy in ("httpx", "httpcore", "anthropic", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
