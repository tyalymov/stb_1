"""Paths in a run are a root and a path under it."""

from __future__ import annotations

import pytest

from longpole.paths import PathRoots, Root, RootedPath


def rooted(root: Root, path: str) -> RootedPath:
    """Shorthand for the expected value."""
    return RootedPath(root=root, path=path)


def test_paths_are_source_build_or_external() -> None:
    """A path under a root is relative to it; anything else keeps its absolute path."""
    roots = PathRoots.of(build_dir="/w/build", source_dir="/w/src")
    assert roots.rooted("/w/src/lib/a.c") == rooted("source", "lib/a.c")
    assert roots.rooted("/w/build/bin/app") == rooted("build", "bin/app")
    assert roots.rooted("/usr/include/stdio.h") == rooted("external", "/usr/include/stdio.h")
    assert roots.rooted("/usr/lib/../include/x.h") == rooted("external", "/usr/include/x.h")


def test_a_root_itself_is_a_dot_and_a_sibling_prefix_is_not_inside() -> None:
    """``/w/src`` is ``.``, while ``/w/src2`` is not under ``/w/src``."""
    roots = PathRoots.of(build_dir=None, source_dir="/w/src")
    assert roots.rooted("/w/src") == rooted("source", ".")
    assert roots.rooted("/w/src2/a.c") == rooted("external", "/w/src2/a.c")


def test_a_build_dir_inside_the_source_dir_is_build() -> None:
    """The longest root wins, so in-tree builds do not look like sources."""
    roots = PathRoots.of(build_dir="/w/src/build", source_dir="/w/src")
    assert roots.rooted("/w/src/build/app") == rooted("build", "app")
    assert roots.rooted("/w/src/main.c") == rooted("source", "main.c")


def test_a_relative_path_is_joined_to_its_base() -> None:
    """The base says what the path is relative to: a working dir, the source dir, the build dir."""
    roots = PathRoots.of(build_dir="/w/build", source_dir="/w/src")
    assert roots.rooted("../src/a.c", base="/w/build") == rooted("source", "a.c")
    assert roots.rooted("obj/a.o", base="/w/build") == rooted("build", "obj/a.o")


@pytest.mark.parametrize("base", [None, "build"])
def test_a_relative_path_without_an_absolute_base_is_refused(base: str | None) -> None:
    """Guessing a base would put a path under the wrong root."""
    roots = PathRoots.of(build_dir="/w/build", source_dir="/w/src")
    with pytest.raises(ValueError, match=r"'a\.c' needs an absolute base"):
        roots.rooted("a.c", base=base)


def test_unknown_roots_leave_everything_external() -> None:
    """A run without a configure capture knows no source dir."""
    roots = PathRoots.of(build_dir=None, source_dir=None)
    assert roots.rooted("/w/src/a.c") == rooted("external", "/w/src/a.c")
