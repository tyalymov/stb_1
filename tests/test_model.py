"""The model's few conveniences behave as documented."""

from __future__ import annotations

from longpole.model import DataVersion, ProcessMetrics


def test_data_version_prints_like_cmake() -> None:
    """``str()`` gives ``major.minor``."""
    assert str(DataVersion(major=1, minor=2)) == "1.2"


def test_process_metrics_cpu_time_sums_user_and_system() -> None:
    """CPU time is user plus system, in microseconds."""
    metrics = ProcessMetrics(max_rss_kib=1, user_time_us=10, system_time_us=5)
    assert metrics.cpu_time_us == 15
