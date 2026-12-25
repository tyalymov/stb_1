"""Paths in a run are a root and a path under it."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole.paths import PathRoots, Root, RootedPath


def rooted(root: Root, path: str) -> RootedPath:
    """Shorthand for the expected value."""
    return RootedPath(root=root, path=path)


def test_paths_are_source_build_or_external() -> None:
    """A path under a root is relative to it; anything else keeps its absolute path."""
    roots = PathRoots.of(build_dir="/w/build", source_root="/w/src")
    assert roots.rooted("/w/src/lib/a.c") == rooted("source", "lib/a.c")
    assert roots.rooted("/w/build/bin/app") == rooted("build", "bin/app")
    assert roots.rooted("/usr/include/stdio.h") == rooted("external", "/usr/include/stdio.h")


def test_a_root_itself_is_a_dot_and_a_sibling_prefix_is_not_inside() -> None:
    """``/w/src`` is ``.``, while ``/w/src2`` is not under ``/w/src``."""
    roots = PathRoots.of(build_dir=None, source_root="/w/src")
    assert roots.rooted("/w/src") == rooted("source", ".")
    assert roots.rooted("/w/src2/a.c") == rooted("external", "/w/src2/a.c")


def test_a_build_dir_inside_the_source_dir_is_build() -> None:
    """The longest root wins, so in-tree builds do not look like sources."""
    roots = PathRoots.of(build_dir="/w/src/build", source_root="/w/src")
    assert roots.rooted("/w/src/build/app") == rooted("build", "app")
    assert roots.rooted("/w/src/main.c") == rooted("source", "main.c")


def test_a_relative_path_is_joined_to_its_base() -> None:
    """The base says what the path is relative to: a working dir, the source dir, the build dir."""
    roots = PathRoots.of(build_dir="/w/build", source_root="/w/src")
    assert roots.rooted("../src/a.c", base="/w/build") == rooted("source", "a.c")
    assert roots.rooted("obj/a.o", base="/w/build") == rooted("build", "obj/a.o")


@pytest.mark.parametrize("base", [None, "build"])
def test_a_relative_path_without_an_absolute_base_is_refused(base: str | None) -> None:
    """Guessing a base would put a path under the wrong root."""
    roots = PathRoots.of(build_dir="/w/build", source_root="/w/src")
    with pytest.raises(ValueError, match=r"'a\.c' needs an absolute base"):
        roots.rooted("a.c", base=base)


def test_a_repo_root_above_the_source_dir_keeps_the_directories_between(tmp_path: Path) -> None:
    """With the repository as the source root, a file of the subproject is ``sub/x.c``."""
    roots = PathRoots.of(build_dir=str(tmp_path / "build"), source_root=str(tmp_path / "repo"))
    assert roots.rooted(str(tmp_path / "repo" / "sub" / "x.c")) == rooted("source", "sub/x.c")


def test_a_symlinked_spelling_matches_the_resolved_root(tmp_path: Path) -> None:
    """CMake writes the path as given; the manifest holds the resolved one. Both are the root."""
    real = tmp_path / "real"
    (real / "src").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    roots = PathRoots.of(build_dir=str(tmp_path / "build"), source_root=str(real / "src"))
    assert roots.rooted(str(link / "src" / "a.c")) == rooted("source", "a.c")
    spelled = PathRoots.of(build_dir=None, source_root=str(link / "src"))
    assert spelled.rooted(str(real / "src" / "a.c")) == rooted("source", "a.c")
    assert spelled.rooted(str(link / "src" / "a.c")) == rooted("source", "a.c")


def test_a_missing_path_is_matched_by_its_text(tmp_path: Path) -> None:
    """On a machine without the files the match is lexical; nothing is resolved or raised."""
    roots = PathRoots.of(build_dir="/gone/build", source_root="/gone/src")
    assert roots.rooted("/gone/src/a.c") == rooted("source", "a.c")
    assert roots.rooted("/gone/elsewhere/a.c") == rooted("external", "/gone/elsewhere/a.c")


def test_unknown_roots_leave_everything_external() -> None:
    """A run without a configure capture knows no source dir."""
    roots = PathRoots.of(build_dir=None, source_root=None)
    assert roots.rooted("/w/src/a.c") == rooted("external", "/w/src/a.c")


def test_realpath_is_asked_only_when_the_path_as_written_is_in_no_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path that matches lexically costs no file system call; an outside one still resolves."""
    import os

    calls: list[str] = []
    real = os.path.realpath

    def spy(path: str) -> str:
        calls.append(path)
        return real(path)

    roots = PathRoots.of(build_dir="/b", source_root="/s")
    monkeypatch.setattr(os.path, "realpath", spy)
    assert roots.rooted("/s/a.c") == RootedPath(root="source", path="a.c")
    assert calls == []
    assert roots.rooted("/usr/include/x.h").root == "external"
    assert len(calls) == 1


def test_roots_without_resolve_never_call_realpath(monkeypatch: pytest.MonkeyPatch) -> None:
    """The form plugins get: an outside path is external as written, normalized."""
    import os

    def refuse(path: str) -> str:
        pytest.fail(f"realpath({path})")

    monkeypatch.setattr(os.path, "realpath", refuse)
    roots = PathRoots(source=("/s",), build=("/b",), resolve=False)
    assert roots.rooted("/usr/lib/../include/x.h") == rooted("external", "/usr/include/x.h")
    assert roots.rooted("/s/a.c") == rooted("source", "a.c")
