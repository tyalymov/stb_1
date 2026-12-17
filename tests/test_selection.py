"""Picking the captures of one pass is a pure function over capture summaries."""

from __future__ import annotations

import pytest

from longpole.assemble import Selection, select_captures
from longpole.errors import UsageError
from longpole.store import CaptureSummary

_HOOKS = {
    "configure": "postGenerate",
    "build": "postCMakeBuild",
    "test": "postCTest",
    "install": "postCMakeInstall",
}


def _cap(
    kind: str,
    second: int,
    *,
    tree: str = "/b",
    problem: str | None = None,
    show_only: bool = False,
) -> CaptureSummary:
    hook = _HOOKS.get(kind, kind)
    return CaptureSummary(
        capture_id=f"20261201T0000{second:02d}.000Z-{kind[:3]}{second:03d}",
        hook=hook,
        build_dir=tree,
        labels=(),
        step_count=0 if problem else 1,
        problem=problem,
        show_only=show_only,
    )


def _ids(selection: Selection) -> list[tuple[str, str]]:
    return [(kind, cap.capture_id) for kind, cap in selection.captures]


def test_each_kind_takes_its_capture_in_pipeline_order() -> None:
    """Each kind takes its capture in pipeline order."""
    pool = [_cap("test", 3), _cap("configure", 1), _cap("build", 2)]
    selection = select_captures(pool, [])
    assert [kind for kind, _ in selection.captures] == ["configure", "build", "test"]
    assert selection.build_dir == "/b"
    assert selection.warnings == ()


def test_a_repeated_kind_takes_the_newest_and_warns() -> None:
    """A repeated kind takes the newest and warns."""
    old, new = _cap("build", 2), _cap("build", 4)
    selection = select_captures([_cap("configure", 1), old, new], [])
    assert ("build", new.capture_id) in _ids(selection)
    assert len(selection.warnings) == 1
    assert "2 build captures" in selection.warnings[0]


def test_tests_older_than_the_build_warn() -> None:
    """Tests older than the build warn."""
    selection = select_captures([_cap("configure", 1), _cap("test", 2), _cap("build", 3)], [])
    assert len(selection.warnings) == 1
    assert "test capture" in selection.warnings[0]
    assert "older than build capture" in selection.warnings[0]


def test_a_build_older_than_the_configure_warns() -> None:
    """A build older than the configure warns."""
    selection = select_captures([_cap("build", 1), _cap("configure", 2)], [])
    assert any("build capture" in w and "older than configure" in w for w in selection.warnings)


def test_several_trees_are_refused_with_the_trees_named() -> None:
    """Several trees are refused with the trees named."""
    pool = [_cap("build", 1, tree="/a"), _cap("build", 2, tree="/b")]
    with pytest.raises(UsageError, match="/a, /b"):
        select_captures(pool, [])


def test_refs_override_their_kind_and_the_rest_comes_from_their_tree() -> None:
    """Refs override their kind and the rest comes from their tree."""
    old_build, new_build = _cap("build", 2), _cap("build", 5)
    pool = [_cap("configure", 1), old_build, new_build, _cap("test", 6)]
    selection = select_captures(pool, [old_build])
    assert _ids(selection) == [
        ("configure", pool[0].capture_id),
        ("build", old_build.capture_id),
        ("test", pool[3].capture_id),
    ]


def test_refs_pick_their_tree_among_several() -> None:
    """Refs pick their tree among several."""
    mine = _cap("build", 2, tree="/b")
    pool = [_cap("build", 1, tree="/a"), mine, _cap("configure", 3, tree="/a")]
    selection = select_captures(pool, [mine])
    assert selection.build_dir == "/b"
    assert _ids(selection) == [("build", mine.capture_id)]


def test_two_refs_of_one_kind_are_refused() -> None:
    """Two refs of one kind are refused."""
    first, second = _cap("build", 1), _cap("build", 2)
    with pytest.raises(UsageError, match="both build captures"):
        select_captures([first, second], [first, second])


def test_refs_across_trees_are_refused() -> None:
    """Refs across trees are refused."""
    build, test = _cap("build", 1, tree="/a"), _cap("test", 2, tree="/b")
    with pytest.raises(UsageError, match="different build trees"):
        select_captures([build, test], [build, test])


def test_a_workflow_ref_is_refused_naming_the_hook() -> None:
    """A workflow ref is refused naming the hook."""
    workflow = _cap("postCMakeWorkflow", 1)
    with pytest.raises(UsageError, match="postCMakeWorkflow"):
        select_captures([workflow], [workflow])


def test_workflow_and_manual_captures_are_ignored_without_refs() -> None:
    """Workflow and manual captures are ignored without refs."""
    pool = [_cap("configure", 1), _cap("postCMakeWorkflow", 2), _cap("manual", 3)]
    selection = select_captures(pool, [])
    assert _ids(selection) == [("configure", pool[0].capture_id)]


def test_a_failed_core_capture_is_skipped_with_a_warning() -> None:
    """A failed core capture is skipped with a warning."""
    good, bad = _cap("build", 2), _cap("build", 3, problem="index missing")
    selection = select_captures([_cap("configure", 1), good, bad], [])
    assert ("build", good.capture_id) in _ids(selection)
    assert any(bad.capture_id in w and "index missing" in w for w in selection.warnings)


def test_a_failed_core_capture_passed_by_ref_is_refused() -> None:
    """A failed core capture passed by ref is refused."""
    bad = _cap("build", 1, problem="index missing")
    with pytest.raises(UsageError, match="index missing"):
        select_captures([bad], [bad])


def test_no_configure_capture_warns() -> None:
    """No configure capture warns."""
    selection = select_captures([_cap("build", 1)], [])
    assert selection.warnings == ("no configure capture: the run has no targets",)


def test_an_empty_store_gives_an_empty_selection_with_a_warning() -> None:
    """An empty store gives an empty selection with a warning."""
    selection = select_captures([], [])
    assert selection.build_dir is None
    assert selection.captures == ()
    assert len(selection.warnings) == 1


def test_a_store_of_only_failed_captures_gives_an_empty_selection() -> None:
    """A store of only failed captures gives an empty selection."""
    selection = select_captures([_cap("build", 1, problem="gone")], [])
    assert selection.build_dir is None
    assert selection.captures == ()
    assert any("gone" in w for w in selection.warnings)


def test_a_ctest_listing_is_not_a_test_session() -> None:
    """``ctest -N`` ran no test: the older real run is taken, and nothing warns."""
    real, listing = _cap("test", 2), _cap("test", 3, show_only=True)
    selection = select_captures([_cap("configure", 1), real, listing], [])
    assert ("test", real.capture_id) in _ids(selection)
    assert selection.warnings == ()


def test_a_ctest_listing_named_by_reference_is_refused() -> None:
    """Naming a ``ctest -N`` capture is an error, not a quiet skip."""
    listing = _cap("test", 3, show_only=True)
    with pytest.raises(UsageError, match="ctest -N"):
        select_captures([_cap("configure", 1), listing], [listing])
