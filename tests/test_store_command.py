"""`longpole store` lists the store by configure key and prunes it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.support.captures import START_MS, sample_pass
from tests.support.text import normalize

LATER_CONTENT = "content/cmake-2026-12-01T00-10-00-0000.json"
LATER_START_MS = START_MS + 600_000
"""The second tree's configure and its first operation, ten minutes after the first tree's."""


def _store(tmp_path: Path) -> tuple[Store, dict[str, str], dict[str, str]]:
    """Two trees: a labelled pass of the first, then a configure and a build of the second."""
    store = Store(tmp_path / "store")
    first = sample_pass(
        store, tmp_path / "one", kinds=("configure", "build", "test"), labels=("ci:42",)
    )
    second = sample_pass(
        store,
        tmp_path / "two",
        kinds=("configure", "build"),
        start_ms=LATER_START_MS,
        content=LATER_CONTENT,
    )
    return store, first, second


def _key(operation_id: str) -> str:
    """The configure key of an operation id."""
    return operation_id.split("/")[0]


def test_listing_shows_each_key_with_its_tree_and_operations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keys come oldest first; operations follow their key, one indented line each."""
    store, first, second = _store(tmp_path)
    assert main(["store", str(store.root)]) == 0
    lines = capsys.readouterr().out.splitlines()
    tree = str((tmp_path / "one").resolve())
    assert lines[0].split() == [_key(first["build"]), tree, "Ninja", "4.5.0"]
    assert [line.split()[0] for line in lines[1:4]] == ["configure", "build", "test"]
    assert lines[2].split()[1:] == [first["build"].split("/")[-1], "7", "snippets", "ci:42"]
    # A key line starts at column 0 and its operations are indented: that tells them apart.
    assert lines[4].startswith(_key(second["build"]))
    assert len(lines) == 7


def test_listing_says_one_snippet_and_keeps_the_labels_in_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The install of the sample pass has one snippet; its labels start where the others do."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "one", kinds=("build", "install"), labels=("ci:42",))
    assert main(["store", str(store.root)]) == 0
    build, install = capsys.readouterr().out.splitlines()[1:]
    assert install.split()[2:] == ["1", "snippet", "ci:42"]
    # The labels column lines up across rows, so the raw lines are compared by position.
    assert build.index("ci:42") == install.index("ci:42")


def test_listing_as_json_names_every_operation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The JSON form is a list of keys with their tree and operations."""
    store, first, second = _store(tmp_path)
    assert main(["store", str(store.root), "--output-format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [entry["key"] for entry in listed] == [_key(first["build"]), _key(second["build"])]
    assert listed[0]["tree"]["generator"] == "Ninja"
    build = listed[0]["operations"][1]
    assert build == {
        "id": first["build"],
        "kind": "build",
        "name": first["build"].split("/")[-1],
        "hook": "postCMakeBuild",
        "labels": ["ci:42"],
        "snippets": 7,
    }
    assert [op["id"] for op in listed[1]["operations"]] == [second["configure"], second["build"]]


def test_an_empty_store_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A store with nothing in it, or none at all, is reported and is not an error."""
    assert main(["store", str(tmp_path / "none")]) == 0
    assert normalize(capsys.readouterr().out) == f"nothing in {tmp_path / 'none'}"


def test_a_store_named_prune_is_listed_as_dot_slash_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bare word is the action, so the help says to write ./prune for such a store."""
    monkeypatch.chdir(tmp_path)
    sample_pass(Store(tmp_path / "prune"), tmp_path / "one", kinds=("configure",))
    assert main(["store", "./prune"]) == 0
    assert "configure" in normalize(capsys.readouterr().out)
    assert main(["store", "prune"]) == 1
    assert "STORE requires an argument" in normalize(capsys.readouterr().err)


OLDER_THAN_ANY_SAMPLE = ["--older-than", "36500d"]
"""Arguments that keep every key of :func:`_store`: its dates are fixed, and 30d would hit them."""


def _pass_at(
    store: Store,
    tree: Path,
    moment: datetime,
    kinds: tuple[str, ...] = ("configure", "build", "test"),
    offset_ms: int = 0,
) -> dict[str, str]:
    """:func:`sample_pass` of a tree whose configure ran at ``moment``, ``offset_ms`` later."""
    return sample_pass(
        store,
        tree,
        kinds=kinds,
        start_ms=int(moment.timestamp() * 1000) + offset_ms,
        content=f"content/cmake-{moment:%Y-%m-%dT%H-%M-%S}-0000.json",
    )


def _builds(store: Store, tree: Path, moment: datetime, count: int) -> list[dict[str, str]]:
    """One key: a configure, then ``count`` builds 100 s apart, each with its test run."""
    first = _pass_at(store, tree, moment)
    later = [
        _pass_at(store, tree, moment, kinds=("build", "test"), offset_ms=100_000 * n)
        for n in range(1, count)
    ]
    return [first, *later]


def _old_key(store: Store, tmp_path: Path) -> dict[str, str]:
    """A pass 60 days old, which the default --older-than deletes."""
    return _pass_at(store, tmp_path / "old", datetime.now(UTC) - timedelta(days=60))


def test_prune_without_options_deletes_keys_older_than_30_days(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key whose newest operation is a day old stays; one 60 days old goes whole."""
    store = Store(tmp_path / "store")
    now = datetime.now(UTC)
    fresh = _pass_at(store, tmp_path / "fresh", now - timedelta(days=1))
    old = _pass_at(store, tmp_path / "old", now - timedelta(days=60))
    assert main(["store", "prune", str(store.root)]) == 0
    # Prune prints one removed id per line for scripts: the lines are the contract.
    assert capsys.readouterr().out.splitlines() == [_key(old["build"])]
    assert store.keys() == [_key(fresh["build"])]


def test_the_default_age_is_30_days(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A key of 29 days stays and one of 31 days goes."""
    store = Store(tmp_path / "store")
    now = datetime.now(UTC)
    kept = _pass_at(store, tmp_path / "kept", now - timedelta(days=29))
    gone = _pass_at(store, tmp_path / "gone", now - timedelta(days=31))
    assert main(["store", "prune", str(store.root)]) == 0
    assert capsys.readouterr().out.splitlines() == [_key(gone["build"])]
    assert store.keys() == [_key(kept["build"])]


def test_the_default_count_is_20_builds(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Of 21 builds of a key, a bare prune deletes the oldest with its test run."""
    store = Store(tmp_path / "store")
    passes = _builds(store, tmp_path / "one", datetime.now(UTC) - timedelta(hours=1), 21)
    assert main(["store", "prune", str(store.root)]) == 0
    assert capsys.readouterr().out.splitlines() == [passes[0]["build"], passes[0]["test"]]
    assert len(store.operations(("build",))) == 20


def test_an_age_option_replaces_the_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--older-than 12h deletes the key of a day ago that the default keeps."""
    store = Store(tmp_path / "store")
    day_old = _pass_at(store, tmp_path / "one", datetime.now(UTC) - timedelta(days=1))
    assert main(["store", "prune", str(store.root), "--older-than", "12h"]) == 0
    assert capsys.readouterr().out.splitlines() == [_key(day_old["build"])]
    assert store.keys() == []


def test_keep_builds_deletes_the_older_builds_with_their_test_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--keep-builds 1 leaves the configure and the newest build with its test run."""
    store = Store(tmp_path / "store")
    first, second, third = _builds(store, tmp_path / "one", datetime.now(UTC), 3)
    assert main(["store", "prune", str(store.root), "--keep-builds", "1"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        first["build"],
        first["test"],
        second["build"],
        second["test"],
    ]
    assert [op.id for op in store.operations()] == [
        first["configure"],
        third["build"],
        third["test"],
    ]


def test_prune_prints_json_for_a_program(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The JSON form is the list of deleted store paths."""
    store, first, second = _store(tmp_path)
    root = str(store.root)
    arguments = ["--keep-builds", "0", *OLDER_THAN_ANY_SAMPLE, "--output-format", "json"]
    assert main(["store", "prune", root, *arguments]) == 0
    assert json.loads(capsys.readouterr().out) == [first["build"], first["test"], second["build"]]


def test_keep_builds_counts_in_each_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Two keys of one build each keep their build under --keep-builds 1; 0 takes every build."""
    store, first, second = _store(tmp_path)
    root = str(store.root)
    assert main(["store", "prune", root, "--keep-builds", "1", *OLDER_THAN_ANY_SAMPLE]) == 0
    assert capsys.readouterr().out == ""
    assert main(["store", "prune", root, "--keep-builds", "0", *OLDER_THAN_ANY_SAMPLE]) == 0
    assert capsys.readouterr().out.splitlines() == [first["build"], first["test"], second["build"]]
    assert [op.id for op in store.operations()] == [first["configure"], second["configure"]]


def test_a_named_build_adds_to_the_default_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--build alone still deletes the old key: the rules add up, as the help says."""
    store = Store(tmp_path / "store")
    now = datetime.now(UTC)
    old = _pass_at(store, tmp_path / "old", now - timedelta(days=60))
    first, second, third = _builds(store, tmp_path / "fresh", now - timedelta(hours=1), 3)
    assert main(["store", "prune", str(store.root), "--build", "latest~1"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        _key(old["build"]),
        second["build"],
        second["test"],
    ]
    assert [op.id for op in store.operations()] == [
        first["configure"],
        first["build"],
        first["test"],
        third["build"],
        third["test"],
    ]


def test_nothing_to_delete_prints_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A fresh key with one build is within every default; the output stays empty."""
    store = Store(tmp_path / "store")
    _pass_at(store, tmp_path / "one", datetime.now(UTC))
    before = store.operations()
    assert main(["store", "prune", str(store.root)]) == 0
    assert capsys.readouterr().out == ""
    assert store.operations() == before


def test_prune_of_a_missing_store_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A path with no store prints no deleted path, and stderr says the store is empty."""
    assert main(["store", "prune", str(tmp_path / "none")]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"nothing in {tmp_path / 'none'}" in normalize(captured.err)


def test_prune_goes_on_past_a_key_in_use_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key a capture writes into stays and is named; the other old key goes and is printed."""
    store, first, second = _store(tmp_path)
    (store.root / _key(first["build"]) / ".staging-0123").mkdir()
    assert main(["store", "prune", str(store.root), "--older-than", "0m"]) == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [_key(second["build"])]
    assert f"not deleted: {_key(first['build'])}: left alone, .staging-" in normalize(captured.err)
    assert store.keys() == [_key(first["build"])]


def test_prune_a_named_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--key deletes the key it names, whole; the other key stays."""
    store, first, second = _store(tmp_path)
    root = str(store.root)
    assert main(["store", "prune", root, "--key", "latest~1", *OLDER_THAN_ANY_SAMPLE]) == 0
    assert capsys.readouterr().out.splitlines() == [_key(first["build"])]
    assert store.keys() == [_key(second["build"])]


def test_prune_a_build_with_its_tests(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--build deletes one build and its test run; the rest of the key stays."""
    store, first, _ = _store(tmp_path)
    root = str(store.root)
    assert main(["store", "prune", root, "--build", "label:ci:42", *OLDER_THAN_ANY_SAMPLE]) == 0
    assert capsys.readouterr().out.splitlines() == [first["build"], first["test"]]
    assert [op.id for op in store.operations() if op.key == _key(first["build"])] == [
        first["configure"]
    ]


def test_prune_resolves_every_reference_before_deleting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One reference that names nothing stops the whole prune, the default rules too."""
    store, _, _ = _store(tmp_path)
    _old_key(store, tmp_path)
    before = store.operations()
    root = str(store.root)
    assert main(["store", "prune", root, "--build", "latest", "--key", "nosuch"]) == 1
    assert "no configure key matches 'nosuch'" in normalize(capsys.readouterr().err)
    assert store.operations() == before


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--keep-builds", "-1"], "--keep-builds must not be negative"),
        (["--older-than=-1d"], "'-1d' is not an age like 90m, 12h or 7d"),
        (["--older-than", "99999999d"], "'99999999d' is longer than 100 years"),
    ],
)
def test_prune_refuses_a_value_out_of_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
) -> None:
    """A negative count or age, or an age past the calendar, deletes nothing; exit code 1."""
    store, _, _ = _store(tmp_path)
    _old_key(store, tmp_path)
    before = store.operations()
    assert main(["store", "prune", str(store.root), *arguments]) == 1
    assert message in normalize(capsys.readouterr().err)
    assert store.operations() == before
