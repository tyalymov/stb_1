"""Paths in a run: a root and a path under it.

A run is read on machines other than the one that built the tree, so it must
not hold absolute paths of the capture machine. Every path is stored as a
:class:`RootedPath`: ``source`` or ``build`` plus a POSIX path relative to that
root, or ``external`` plus the absolute path for what lies outside both
(system headers, toolchains). Windows paths are out of scope.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

Root = Literal["source", "build", "external"]


@dataclass(frozen=True, kw_only=True)
class RootedPath:
    """A path told apart by what it is relative to.

    Attributes:
        root: ``source`` and ``build`` for the two trees, ``external`` for anything else.
        path: POSIX path. Relative to the root for ``source`` and ``build``,
            with ``.`` for the root itself; absolute for ``external``.
    """

    root: Root
    path: str


def _spellings(paths: Iterable[str | None]) -> tuple[str, ...]:
    """Each path as written and resolved, normalised, without duplicates or blanks."""
    found: dict[str, None] = {}
    for path in paths:
        if path:
            found[os.path.normpath(path)] = None
            found[os.path.realpath(path)] = None
    return tuple(found)


def _under(root: str, path: str) -> str | None:
    """``path`` relative to ``root`` as a POSIX string, or ``None`` when it is not inside."""
    if path == root:
        return "."
    prefix = root if root.endswith("/") else root + "/"
    return path[len(prefix) :] if path.startswith(prefix) else None


@dataclass(frozen=True, kw_only=True)
class PathRoots:
    """The two trees of a run, each under every spelling it is known by.

    A tree has several spellings when a symlink is involved: CMake writes the
    path as given on the command line, ``tree.json`` holds the resolved one.

    Attributes:
        source: Spellings of the source directory; empty when it is unknown.
        build: Spellings of the build directory; empty when it is unknown.
        resolve: Whether a path that matches no root as written is looked up
            through symlinks. Reading the records does. The roots a plugin gets
            do not: a plugin can root many paths, such as every header of every
            compile trace, and each lookup asks the file system.
    """

    source: tuple[str, ...]
    build: tuple[str, ...]
    resolve: bool = True

    @classmethod
    def of(
        cls,
        *,
        build_dir: str | None,
        source_dir: str | None,
        build_spellings: Sequence[str] = (),
    ) -> PathRoots:
        """Build the roots; each given path and each extra build spelling also counts resolved."""
        return cls(
            source=_spellings([source_dir]),
            build=_spellings([build_dir, *build_spellings]),
        )

    def rooted(self, path: str, *, base: str | None = None) -> RootedPath:
        """Classify ``path``.

        A relative path is first joined to ``base``. The path is matched
        lexically, then, if that fails and :attr:`resolve` is set, by its
        realpath. The longest root wins, so a build directory inside the source
        tree gives ``build``. A path in neither tree is ``external``: with its
        realpath when :attr:`resolve` is set, else normalized as written.

        Raises:
            ValueError: The path is relative and ``base`` is missing or relative.
        """
        if not PurePosixPath(path).is_absolute():
            if base is None or not PurePosixPath(base).is_absolute():
                raise ValueError(f"relative path {path!r} needs an absolute base, got {base!r}")
            path = f"{base}/{path}"
        lexical = self._match(os.path.normpath(path))
        if lexical is not None:
            return lexical
        if not self.resolve:
            return RootedPath(root="external", path=os.path.normpath(path))
        # realpath touches the file system, so it is asked only when the path as
        # written is in neither tree.
        resolved = os.path.realpath(path)
        return self._match(resolved) or RootedPath(root="external", path=resolved)

    def _match(self, candidate: str) -> RootedPath | None:
        """The tree ``candidate`` lies in, under the longest spelling, or ``None``."""
        best: tuple[int, RootedPath] | None = None
        trees: tuple[tuple[Root, tuple[str, ...]], ...] = (
            ("source", self.source),
            ("build", self.build),
        )
        for root, spellings in trees:
            for spelling in spellings:
                inside = _under(spelling, candidate)
                if inside is not None and (best is None or len(spelling) > best[0]):
                    best = (len(spelling), RootedPath(root=root, path=inside))
        return best[1] if best is not None else None
