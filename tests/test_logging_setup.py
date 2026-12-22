"""Each long-running program has its own log, and a log that can't roll over keeps being written."""

from __future__ import annotations

import logging

import pytest

from gta6clips import logging_setup
from gta6clips.logging_setup import SafeRotatingFileHandler, log_name


def _record(text):
    return logging.LogRecord("t", logging.INFO, __file__, 1, text, None, None)


def test_the_watcher_and_the_review_page_have_their_own_logs():
    assert log_name("watch") == "watch.log" and log_name("review") == "review.log"
    assert log_name("scan") == log_name() == "orchestrator.log"


@pytest.fixture
def handler(tmp_path):
    h = SafeRotatingFileHandler(tmp_path / "a.log", maxBytes=50, backupCount=2, encoding="utf-8")
    yield h
    h.close()


def test_a_full_log_rolls_over(tmp_path, handler):
    for i in range(3):
        handler.emit(_record(f"{i} " + "x" * 40))
    assert (tmp_path / "a.log").read_text().startswith("2 ")
    assert (tmp_path / "a.log.1").read_text().startswith("1 ")


def test_a_log_in_use_elsewhere_keeps_every_message_and_the_older_logs(tmp_path, handler, monkeypatch):
    (tmp_path / "a.log.1").write_text("older")
    real, busy = logging_setup.os.rename, [True]

    def rename(src, dst):
        if busy[0]:
            raise PermissionError(32, "in use")
        real(src, dst)

    monkeypatch.setattr(logging_setup.os, "rename", rename)
    for i in range(3):
        handler.emit(_record(f"{i} " + "x" * 40))
    assert [line[0] for line in (tmp_path / "a.log").read_text().splitlines()] == ["0", "1", "2"]
    assert (tmp_path / "a.log.1").read_text() == "older"
    busy[0] = False
    handler._retry_at = 0.0
    handler.emit(_record("3 later"))
    assert (tmp_path / "a.log").read_text().startswith("3 later")
    assert (tmp_path / "a.log.2").read_text() == "older"
