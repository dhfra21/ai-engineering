"""Shared test setup: keep the call log of test runs out of results/trajectories.jsonl."""
import pytest

from agent import config


@pytest.fixture(autouse=True)
def _log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_PATH", tmp_path / "trajectories.jsonl")
