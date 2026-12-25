"""`longpole store` lists the store by configure key, shows an operation and prunes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import REPORTS, Store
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
    assert main(["store", "--store", str(store.root)]) == 0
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
    assert main(["store", "--store", str(store.root)]) == 0
    build, install = capsys.readouterr().out.splitlines()[1:]
    assert install.split()[2:] == ["1", "snippet", "ci:42"]
    # The labels column lines up across rows, so the raw lines are compared by position.
    assert build.index("ci:42") == install.index("ci:42")


def test_listing_as_json_names_every_operation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The JSON form is a list of keys with their tree and operations."""
    store, first, second = _store(tmp_path)
    assert main(["store", "--store", str(store.root), "--output-format", "json"]) == 0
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


def test_a_label_keeps_only_the_operations_that_carry_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--label leaves out operations without the label, and keys left empty by it."""
    store, first, _ = _store(tmp_path)
    root = str(store.root)
    assert main(["store", "--store", root, "--label", "ci:42", "--output-format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [op["id"] for entry in listed for op in entry["operations"]] == list(first.values())


def test_an_empty_store_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A store with nothing in it, or none at all, is reported and is not an error."""
    assert main(["store", "--store", str(tmp_path / "none")]) == 0
    assert normalize(capsys.readouterr().out) == f"nothing in {tmp_path / 'none'}"


def test_show_prints_the_latest_operation_with_its_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a reference `show` takes the newest operation of any kind."""
    store, _, second = _store(tmp_path)
    assert main(["store", "show", "--store", str(store.root)]) == 0
    out = normalize(capsys.readouterr().out)
    assert second["build"] in out
    assert "postCMakeBuild" in out
    assert "box, macOS 25.6.0, 12 CPUs" in out
    assert "warning: tests not listed" in out


def test_show_finds_a_configure_by_its_key_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key prefix names the configure; the JSON adds the manifest and the tree."""
    store, first, _ = _store(tmp_path)
    prefix = _key(first["configure"])[: len("2026-12-01_00-00-00")]
    root = str(store.root)
    assert main(["store", "show", prefix, "--store", root, "--output-format", "json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["id"] == first["configure"]
    assert shown["kind"] == "configure"
    assert (shown["snippets"], shown["fileapi"], shown["test_listing"]) == (2, True, False)
    assert shown["compile_traces"] == 0
    assert shown["manifest"]["labels"] == ["ci:42"]
    assert shown["tree"]["build_dir"] == str((tmp_path / "one").resolve())


def test_show_by_a_prefix_of_the_start_by_label_and_by_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An op time prefix, label:<x> and the id name operations; a reference to nothing fails."""
    store, first, _ = _store(tmp_path)
    root = str(store.root)
    test_name = first["test"].split("/")[-1]
    assert main(["store", "show", test_name[:19], "--store", root]) == 0
    assert first["test"] in normalize(capsys.readouterr().out)
    assert main(["store", "show", "label:ci:42", "--store", root]) == 0
    assert first["test"] in normalize(capsys.readouterr().out)
    assert main(["store", "show", first["test"], "--store", root]) == 0, "the id it prints"
    assert first["test"] in normalize(capsys.readouterr().out)
    assert main(["store", "show", "latest~9", "--store", root]) == 1
    assert "the store has only 5 operation(s)" in normalize(capsys.readouterr().err)


def test_prune_keeps_the_newest_keys(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--keep N deletes whole keys beyond the N newest and prints them."""
    store, first, second = _store(tmp_path)
    assert main(["store", "prune", "--keep", "1", "--store", str(store.root)]) == 0
    # Prune prints one removed id per line for scripts: the lines are the contract.
    assert capsys.readouterr().out.splitlines() == [_key(first["build"])]
    assert store.keys() == [_key(second["build"])]


def test_prune_by_key_and_by_age(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--key deletes the keys it names; --older-than the keys whose newest operation is old."""
    store, first, second = _store(tmp_path)
    root = str(store.root)
    now = datetime.now(UTC)
    sample_pass(
        store,
        tmp_path / "three",
        kinds=("configure",),
        start_ms=int(now.timestamp() * 1000),
        content=f"content/cmake-{now:%Y-%m-%dT%H-%M-%S}-0000.json",
    )
    (fresh,) = set(store.keys()) - {_key(first["build"]), _key(second["build"])}
    # Prune prints one removed id per line for scripts: the lines are the contract.
    assert main(["store", "prune", "--key", "latest~1", "--store", root]) == 0
    assert capsys.readouterr().out.splitlines() == [_key(second["build"])]
    assert main(["store", "prune", "--older-than", "1d", "--store", root]) == 0
    assert capsys.readouterr().out.splitlines() == [_key(first["build"])]
    assert store.keys() == [fresh]


def test_prune_a_build_with_its_report_and_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--build deletes one build, its report and its test run; the rest of the key stays."""
    store, first, _ = _store(tmp_path)
    build = store.resolve(first["build"].split("/")[-1])
    report = build.key_dir / REPORTS / str(build.name)
    report.mkdir(parents=True)
    root = str(store.root)
    assert main(["store", "prune", "--build", "label:ci:42", "--store", root]) == 0
    assert capsys.readouterr().out.splitlines() == [
        first["build"],
        f"{_key(first['build'])}/{REPORTS}/{build.name}",
        first["test"],
    ]
    assert not build.path.exists() and not report.exists()
    assert [op.id for op in store.operations() if op.key == _key(first["build"])] == [
        first["configure"]
    ]


def test_prune_resolves_every_reference_before_deleting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One reference that names nothing stops the whole prune."""
    store, _, _ = _store(tmp_path)
    before = store.operations()
    root = str(store.root)
    assert main(["store", "prune", "--build", "latest", "--key", "nosuch", "--store", root]) == 1
    assert "no configure key matches 'nosuch'" in normalize(capsys.readouterr().err)
    assert store.operations() == before


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "give --build REF, --key REF, --keep N or --older-than AGE"),
        (["--keep", "-1"], "--keep must not be negative"),
    ],
)
def test_prune_refuses_to_guess(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
) -> None:
    """With no selector, or a negative count, nothing is deleted and the exit code is 1."""
    store, _, _ = _store(tmp_path)
    before = store.operations()
    assert main(["store", "prune", *arguments, "--store", str(store.root)]) == 1
    assert message in normalize(capsys.readouterr().err)
    assert store.operations() == before
