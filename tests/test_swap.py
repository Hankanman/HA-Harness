"""Tests for changing an integration's version in a built instance."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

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


@pytest.mark.parametrize("error", [plugins.PluginError, KeyboardInterrupt])
@pytest.mark.parametrize("copied", [True, False])
def test_the_old_code_comes_back_if_the_new_cannot_be_installed(
    instance, monkeypatch, copied: bool, error: type[BaseException]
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
        raise error("offline")

    monkeypatch.setattr(sources, "install", fail)
    with pytest.raises(error, match="offline"):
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
    assert swap.logged_errors(instance.path) == {}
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
    errors = swap.logged_errors(tmp_path)
    assert list(errors) == [
        "ERROR (MainThread) [custom_components.thing] broke",
        "CRITICAL (MainThread) [y] worse",
    ]
    assert [len(traceback.splitlines()) for traceback in errors.values()] == [2, 0]


def test_entry_versions(tmp_path) -> None:
    assert swap.entry_versions(tmp_path, "thing") == {}
    (tmp_path / ".storage").mkdir()
    entries = [
        {"domain": "thing", "entry_id": "a", "title": "Home", "version": 18},
        {"domain": "thing", "entry_id": "b", "title": "Home", "version": 3}
        | {"minor_version": 2},
        {"domain": "other", "entry_id": "c", "title": "Not this", "version": 1},
    ]
    (tmp_path / ".storage" / "core.config_entries").write_text(
        json.dumps({"data": {"entries": entries}})
    )
    assert swap.entry_versions(tmp_path, "thing") == {
        "a": ("Home", "18.1"),
        "b": ("Home", "3.2"),
    }


def test_what_counts_as_a_problem() -> None:
    fine = [
        {"title": "a", "state": "loaded"},
        {"title": "b", "state": "not_loaded", "disabled_by": "user"},
    ]
    assert swap.problems("thing", fine, {"ERROR [something] else broke": ""}) == []
    entries = [
        {"title": "a", "state": "migration_error"},
        {"title": "b", "state": "setup_retry", "reason": "no hub"},
    ]
    older, retry, logged = swap.problems(
        "thing", entries, {"ERROR [custom_components.thing] broke": ""}
    )
    assert "'a' is migration_error: this code can't use the version" in older
    assert "'b' is setup_retry: no hub" in retry
    assert logged == "it logged 1 error"


def test_an_error_through_the_integrations_code_is_its_own() -> None:
    """Home Assistant logs what a listener raises under its own name."""
    trace = 'File "/x/custom_components/thing/__init__.py", line 3, in moved\n'
    line = "ERROR (MainThread) [homeassistant] Error doing job"
    assert swap.problems("thing", [], {line: trace}) == ["it logged 1 error"]
    assert swap.problems("thin", [], {line: trace}) == []


def test_the_notes_come_back_if_they_cannot_be_saved(instance, monkeypatch) -> None:
    before = json.loads((instance.path / "harness.json").read_text())
    saves: list[int] = []
    save = Instance.save

    def fail_once(self: Instance) -> None:
        saves.append(1)
        if len(saves) == 1:
            raise OSError("full")
        save(self)

    monkeypatch.setattr(sources, "install", lambda *_a: "9")
    monkeypatch.setattr(Instance, "save", fail_once)
    with pytest.raises(OSError, match="full"):
        swap.replace_code(
            instance, instance.plugins()[0][0], sources.Source("release", "9")
        )
    assert json.loads((instance.path / "harness.json").read_text()) == before


@pytest.mark.parametrize("half_installed", [True, False])
def test_a_swap_after_a_killed_one_still_has_the_old_code(
    instance, monkeypatch, half_installed: bool
) -> None:
    code = instance.path / "custom_components" / "thing"
    code.unlink()
    aside = instance.path / ".thing.swapped-out"
    aside.mkdir()
    (aside / "manifest.json").write_text("{}")
    if half_installed:
        code.mkdir()

    def fail(*_args: object) -> str:
        raise plugins.PluginError("offline")

    monkeypatch.setattr(sources, "install", fail)
    with pytest.raises(plugins.PluginError, match="offline"):
        swap.replace_code(
            instance, instance.plugins()[0][0], sources.Source("release", "9")
        )
    assert (code / "manifest.json").is_file()
    assert not aside.exists()


class Running:
    """What the command does to Home Assistant, without one."""

    def __init__(self, monkeypatch, *, state: str = "loaded", ready: bool = True):
        self.did: list[str] = []
        self.on = True

        def wait_until_ready(_self: Instance) -> dict[str, str]:
            if not ready:
                raise InstanceError("never set up")
            return {}

        client = SimpleNamespace(
            config_entries=lambda _domain: [{"title": "Home", "state": state}]
        )
        for name, value in {
            "is_running": lambda _self: self.on,
            "stop": lambda _self: self._turn("stop", on=False),
            "start": lambda _self: self._turn("start", on=True),
            "wait_until_ready": wait_until_ready,
            "wait_for_running": lambda _self: None,
            "client": lambda _self: client,
        }.items():
            monkeypatch.setattr(Instance, name, value)

    def _turn(self, what: str, *, on: bool) -> None:
        self.did.append(what)
        self.on = on


@pytest.mark.parametrize(
    ("state", "ready", "code"),
    [("loaded", True, 0), ("setup_error", True, 1), ("loaded", False, 1)],
)
def test_the_exit_code_says_how_it_went(
    instance, tmp_path, monkeypatch, state: str, ready: bool, code: int
) -> None:
    home = Running(monkeypatch, state=state, ready=ready)
    log = instance.path / "home-assistant.log"
    log.write_text("2026-12-24 10:00:00.1 ERROR (X) [custom_components.thing] old\n")
    new = _code(tmp_path, "2")
    args = ["--to", str(new), "--dir", str(instance.path), "--wait", "0.01"]
    assert _run(*args) == code
    assert home.did == ["stop", "start"]
    assert home.on


def test_home_assistant_dying_is_an_error(instance, tmp_path, monkeypatch) -> None:
    home = Running(monkeypatch)
    monkeypatch.setattr(Instance, "start", lambda _self: setattr(home, "on", False))
    args = ["--dir", str(instance.path), "--wait", "0.01"]
    with pytest.raises(InstanceError, match="stopped by itself"):
        _run("--to", str(_code(tmp_path, "2")), *args)


def test_a_failed_swap_says_the_instance_is_stopped(
    instance, tmp_path, monkeypatch, capsys
) -> None:
    home = Running(monkeypatch)
    new = _code(tmp_path, "2")

    def fail(*_args: object) -> str:
        raise plugins.PluginError("offline")

    monkeypatch.setattr(sources, "install", fail)
    with pytest.raises(plugins.PluginError, match="offline"):
        _run("--to", str(new), "--dir", str(instance.path))
    assert home.did == ["stop"]
    err = capsys.readouterr().err
    assert "still 1 (local" in err
    assert "the instance is stopped" in err
