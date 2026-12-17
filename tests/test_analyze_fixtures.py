"""``longpole analyze`` over captures of the real fixture projects."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from longpole.cli import main
from tests.support.cmake import CMakeProject
from tests.support.reports import validate_report

pytestmark = [pytest.mark.cmake, pytest.mark.slow]

Sections = dict[str, Any]


def _sections(
    project: CMakeProject,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *build_args: str,
) -> Sections:
    """Enable, build, assemble, enrich and analyze; the report must be valid."""
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build(*build_args)
    for command in ("assemble", "enrich"):
        assert main([command, "--store", str(store)]) == 0
    capsys.readouterr()
    assert main(["analyze", "--store", str(store), "--output-format", "json"]) == 0
    document = json.loads(capsys.readouterr().out)
    validate_report(store / "runs" / document["run"]["id"])
    return {key: section["data"] for key, section in document["sections"].items()}


def _build_chain(data: Sections) -> dict[str, Any]:
    return next(c for c in data["core.critical_path"]["chains"] if c["session"] == "build")


def test_chain_summary_counts_its_three_targets(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a real build the phases and the target mix match what the fixture does."""
    data = _sections(chain, tmp_path, capsys)
    summary = data["core.summary"]
    assert {(p["role"], p["count"]) for p in summary["phases"]} == {
        ("custom", 3),
        ("compile", 3),
        ("link", 3),
        ("configure", 1),
        ("generate", 1),
    }
    build = next(s for s in summary["sessions"] if s["kind"] == "build")
    assert build["failed_count"] == 0
    assert build["span_ms"] >= build["busy_ms"] > 0
    by_name = {t["name"]: t for t in summary["slowest_targets"]}
    assert set(by_name) == {"a", "b", "c"}
    assert all("1 compile" in t["detail"] and "1 link" in t["detail"] for t in by_name.values())
    custom = summary["slowest_custom"]
    assert len(custom) == 3
    assert custom[0]["total_ms"] >= 600, "gen_a.c sleeps 0.6 s and tops the custom table"
    assert custom[0]["name"].endswith("gen_a.c")
    assert summary["hints"] == []


def test_chain_sizes_follow_the_target_types(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """The chain writes three objects, two shared libraries, one executable and three sources."""
    sizes = _sections(chain, tmp_path, capsys)["core.sizes"]
    kinds = {k["kind"]: k["count"] for k in sizes["by_kind"]}
    assert kinds["object"] == 3
    assert kinds["library"] == 2
    assert kinds["executable"] == 1
    assert kinds["generated"] == 3
    largest = [a["size_bytes"] for a in sizes["largest"]]
    assert all(size > 0 for size in largest)
    assert largest == sorted(largest, reverse=True)
    assert {t["target"] for t in sizes["by_target"]} == {"a", "b", "c"}
    assert sizes["total_bytes"] == sum(k["total_bytes"] for k in sizes["by_kind"])


def test_chain_bound_ends_at_the_last_link_and_stays_under_the_span(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """A lower bound on the build's time is at most the time it took, give or take 2 ms a link."""
    data = _sections(chain, tmp_path, capsys)
    build = _build_chain(data)
    assert build["links"][-1]["kind"] == "link" and build["links"][-1]["target"] == "c"
    assert build["lower_bound_ms"] <= build["span_ms"] + 2 * len(build["links"])
    assert data["core.critical_path"]["unattributed"] == []


def test_fanout_overlaps_its_generators_and_its_chain_is_short(
    tmp_path: Path, fanout: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """Eight independent sleeps under eight jobs overlap, so the chain is one sleep long."""
    data = _sections(fanout, tmp_path, capsys, "--parallel", "8")
    (build_use,) = [u for u in data["core.utilization"]["sessions"] if u["kind"] == "build"]
    assert build_use["peak_parallelism"] >= 4
    assert build_use["average_parallelism"] > 1.5
    assert build_use["active_ms"] > 0
    build = _build_chain(data)
    assert [link["kind"] for link in build["links"]] == ["custom", "compile", "link"]
    busy_ms = next(s for s in data["core.summary"]["sessions"] if s["kind"] == "build")["busy_ms"]
    assert build["lower_bound_ms"] < busy_ms / 2
    assert 300 <= build["lower_bound_ms"] <= build["span_ms"] + 2 * len(build["links"])
