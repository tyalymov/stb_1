"""A report is read on machines other than the one that built the tree.

So a path in it is a root and a path under it. Windows paths are out of scope.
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
    root: Root
    # POSIX. Relative to the root for ``source`` and ``build``, with ``.`` for the
    # root itself; absolute for ``external``.
    path: str


def _spellings(paths: Iterable[str | None]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(os.path.normpath(path) for path in paths if path))


def _under(root: str, path: str) -> str | None:
    if path == root:
        return "."
    prefix = root if root.endswith("/") else root + "/"
    return path[len(prefix) :] if path.startswith(prefix) else None


@dataclass(frozen=True, kw_only=True)
class PathRoots:
    """The two trees of a run, each under every spelling it is known by.

    A tree has several spellings when a symlink is involved: CMake writes the
    path as given on the command line, ``tree.json`` holds the resolved one.
    """

    # Empty when the directory is unknown, as is ``build``.
    source: tuple[str, ...]
    build: tuple[str, ...]

    @classmethod
    def of(
        cls,
        *,
        build_dir: str | None,
        source_dir: str | None,
        build_spellings: Sequence[str | None] = (),
        source_spellings: Sequence[str | None] = (),
    ) -> PathRoots:
        return cls(
            source=_spellings([source_dir, *source_spellings]),
            build=_spellings([build_dir, *build_spellings]),
        )

    def rooted(self, path: str, *, base: str | None = None) -> RootedPath:
        """By the text alone, without the file system.

        The longest root wins, so a build directory inside the source tree gives ``build``.
        """
        if not PurePosixPath(path).is_absolute():
            if base is None or not PurePosixPath(base).is_absolute():
                raise ValueError(f"relative path {path!r} needs an absolute base, got {base!r}")
            path = f"{base}/{path}"
        normalized = os.path.normpath(path)
        return self._match(normalized) or RootedPath(root="external", path=normalized)

    def _match(self, candidate: str) -> RootedPath | None:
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
