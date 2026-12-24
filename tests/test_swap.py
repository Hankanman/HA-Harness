"""Tests for changing an integration's version in a built instance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness import cli, plugins, sources, swap
from harness.instance import Instance, InstanceError
from harness.plugins import LocalIntegration
from harness.plugins.aod import plugin as aod


def _code(root: Path, version: str, domain: str = "thing") -> Path:
    code = root / version / domain
    code.mkdir(parents=True)
    (code / "manifest.json").write_text(
        json.dumps({"domain": domain, "version": version})
    )
    return code


def _local(path: Path) -> sources.Source:
    return sources.Source(sources.LOCAL, str(path))


@pytest.fixture
def instance(tmp_path) -> Instance:
    """One with version 1 of an integration linked by path."""
    code = _code(tmp_path, "1")
    return Instance.create(
        tmp_path / "inst",
        profile_name=None,
        integrations=[(LocalIntegration(code), _local(code))],
        days=0,
        seed="s",
        time_zone="UTC",
        port=1,
    )


def _run(*args: str) -> int:
    parsed = cli.build_parser().parse_args(["swap", *args])
    return parsed.func(parsed)


def test_only_the_code_and_its_notes_change(instance, tmp_path, capsys) -> None:
    kept = instance.path / ".storage" / "thing"
    kept.write_text("learned")
    new = _code(tmp_path, "2")
    assert _run("--to", str(new), "--dir", str(instance.path), "--no-start") == 0
    after = Instance.load(instance.path)
    notes = after.integrations["thing"]
    assert (notes["version"], notes["source"]["value"]) == ("2", str(new))
    linked = instance.path / "custom_components" / "thing"
    assert linked.resolve() == new
    assert kept.read_text() == "learned"
    assert not list(instance.path.glob(".*.swapped-out"))
    # The code that was linked is only unlinked.
    assert (tmp_path / "1" / "thing" / "manifest.json").is_file()
    out = capsys.readouterr().out
    assert "from          1 (local" in out
    assert "to            2 (local" in out


@pytest.mark.parametrize("copied", [True, False])
def test_the_old_code_comes_back_if_the_new_cannot_be_installed(
    instance, monkeypatch, copied: bool
) -> None:
    code = instance.path / "custom_components" / "thing"
    if copied:
        code.unlink()
        code.mkdir()
        (code / "manifest.json").write_text("{}")
    before = json.loads((instance.path / "harness.json").read_text())

    def fail(*_args: object) -> str:
        code.mkdir()
        (code / "half").write_text("")
        raise plugins.PluginError("offline")

    monkeypatch.setattr(sources, "install", fail)
    with pytest.raises(plugins.PluginError, match="offline"):
        swap.replace_code(
            instance, instance.plugins()[0][0], sources.Source("release", "9")
        )
    assert code.is_symlink() is not copied
    assert (code / "manifest.json").is_file()
    assert not (code / "half").exists()
    assert json.loads((instance.path / "harness.json").read_text()) == before


def test_what_cannot_be_swapped_is_refused(instance) -> None:
    with pytest.raises(InstanceError, match=r"doesn't have aod .*it has thing"):
        swap.check(instance, aod)
    instance.meta["integrations"]["aod"] = {"local": True}
    with pytest.raises(InstanceError, match="installed by path"):
        swap.check(instance, aod)


def test_the_old_log_is_set_aside(instance) -> None:
    swap.set_log_aside(instance)  # none yet
    log = instance.path / "home-assistant.log"
    log.write_text("2026-12-24 10:00:00.1 ERROR (MainThread) [x] old\n")
    swap.set_log_aside(instance)
    assert swap.logged_errors(instance.path) == []
    assert "old" in (instance.path / "home-assistant.before-swap.log").read_text()


def test_each_error_is_listed_once(tmp_path) -> None:
    (tmp_path / "home-assistant.log").write_text(
        "2026-12-24 10:00:00.1 ERROR (MainThread) [custom_components.thing] broke\n"
        "Traceback (most recent call last):\n"
        "ValueError: ERROR not a line of its own\n"
        "2026-12-24 10:00:01.1 WARNING (MainThread) [x] an ERROR in a warning\n"
        "2026-12-24 10:00:02.1+00:00 ERROR (MainThread) [custom_components.thing] broke\n"
        "2026-12-24 10:00:03.1 CRITICAL (MainThread) [y] worse\n"
    )
    assert swap.logged_errors(tmp_path) == [
        "ERROR (MainThread) [custom_components.thing] broke",
        "CRITICAL (MainThread) [y] worse",
    ]


def test_entry_versions(tmp_path) -> None:
    assert swap.entry_versions(tmp_path, "thing") == {}
    (tmp_path / ".storage").mkdir()
    entries = [
        {"domain": "thing", "title": "Home", "version": 18, "minor_version": 2},
        {"domain": "thing", "title": "Old", "version": 3},
        {"domain": "other", "title": "Not this", "version": 1},
    ]
    (tmp_path / ".storage" / "core.config_entries").write_text(
        json.dumps({"data": {"entries": entries}})
    )
    assert swap.entry_versions(tmp_path, "thing") == {"Home": "18.2", "Old": "3.1"}


def test_what_counts_as_a_problem() -> None:
    fine = [
        {"title": "a", "state": "loaded"},
        {"title": "b", "state": "not_loaded", "disabled_by": "user"},
    ]
    assert swap.problems("thing", fine, ["ERROR [something] else broke"]) == []
    entries = [
        {"title": "a", "state": "migration_error"},
        {"title": "b", "state": "setup_retry", "reason": "no hub"},
    ]
    older, retry, logged = swap.problems(
        "thing", entries, ["ERROR [custom_components.thing] broke"]
    )
    assert "'a' is migration_error: this code can't use the version" in older
    assert "'b' is setup_retry: no hub" in retry
    assert logged == "it logged 1 error"
