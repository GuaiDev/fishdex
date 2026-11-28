import logging

import pytest

from src.services import memory_guard
from src.settings import memory_budget_mb


def test_memory_budget_defaults_to_1500(monkeypatch):
    monkeypatch.delenv("MEMORY_BUDGET_MB", raising=False)

    assert memory_budget_mb() == 1500


def test_memory_budget_reads_environment(monkeypatch):
    monkeypatch.setenv("MEMORY_BUDGET_MB", "2048")

    assert memory_budget_mb() == 2048


@pytest.mark.parametrize("value", ["nope", "0", "-10"])
def test_memory_budget_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("MEMORY_BUDGET_MB", value)

    with pytest.raises(ValueError, match="MEMORY_BUDGET_MB"):
        memory_budget_mb()


def test_checkpoint_is_silent_under_budget(monkeypatch, caplog):
    monkeypatch.setattr(memory_guard, "rss_mb", lambda: 100.0)

    with caplog.at_level(logging.WARNING):
        memory_guard.checkpoint("tile -79.0, 44.5", budget_mb=150)

    assert not caplog.records


def test_checkpoint_logs_and_fails_over_budget(monkeypatch, caplog):
    monkeypatch.setattr(memory_guard, "rss_mb", lambda: 151.25)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(MemoryError, match="stretch ABC.*151.2 MiB.*150.0 MiB"):
            memory_guard.checkpoint("stretch ABC", budget_mb=150)

    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert "stretch ABC" in caplog.records[0].getMessage()
    assert "151.2 MiB" in caplog.records[0].getMessage()
    assert "150.0 MiB" in caplog.records[0].getMessage()


def test_checkpoint_uses_configured_budget(monkeypatch):
    monkeypatch.setattr(memory_guard, "rss_mb", lambda: 1501.0)
    monkeypatch.delenv("MEMORY_BUDGET_MB", raising=False)

    with pytest.raises(MemoryError, match="lake Ontario"):
        memory_guard.checkpoint("lake Ontario")


def test_rss_mb_reports_positive_value():
    assert memory_guard.rss_mb() > 0
