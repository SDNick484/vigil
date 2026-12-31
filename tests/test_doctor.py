import contextlib
import json
import os
import shutil
import sqlite3
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from tests.conftest import HANDMADE_PROJECT_DIR, T0, VigilEnv, break_index, make_event
from vigil import cli, mounts, setup
from vigil.commands import doctor
from vigil.config import load_config
from vigil.fleet.events import Event
from vigil.fleet.outbox import HUB
from vigil.fleet.store import append, epoch, open_store, set_cursor, set_source
from vigil.paths import fleet_path
from vigil.setup import Health

CLAUDE_OUT = "2.1.312 (Claude Code)\n  --bg  Start in the background\n  attach\n  agents\n"
CLAUDE_OLD = "1.0.0 (Claude Code)\n"
UP = Health("vigil", "0.1.0")


class Doctor:
    """A `vigil doctor` run in a healthy world: every check passes until a test breaks one."""

    def __init__(
        self, env: VigilEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: object
    ) -> None:
        self.env = env
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.capsys: pytest.CaptureFixture[str] = capsys  # type: ignore[assignment]
        self.home = tmp_path / "home"
        self.config_home = tmp_path / "xdg_config"
        self.vigil = self.home / ".local" / "bin" / "vigil"
        self.vigil.parent.mkdir(parents=True)
        self.vigil.write_text("#!/bin/sh\n")
        self.vigil.chmod(0o755)
        monkeypatch.setattr(setup, "vigil_executable", lambda: self.vigil)
        monkeypatch.setenv("PATH", f"{env.bin.directory}{os.pathsep}{self.vigil.parent}")
        monkeypatch.setenv("DISPLAY", ":0")
        env.bin.install("claude", stdout=CLAUDE_OUT)
        env.bin.install("xterm")
        env.bin.install("bwrap")
        env.bin.install("pasta")
        # Broken on purpose, so it has format drift.
        shutil.rmtree(env.claude_home / "projects" / HANDMADE_PROJECT_DIR)
        self.port(UP)
        self.installed()

    def port(self, health: Health) -> None:
        self.monkeypatch.setattr(setup, "probe_health", lambda port, timeout=1.0: health)

    def installed(self, command: str | None = None) -> Path:
        """An autostart entry that runs `command` (this world's vigil by default)."""
        path = setup.entry_path("autostart", self.config_home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"[Desktop Entry]\nExec={command or self.vigil} serve\n")
        return path

    def config(self, text: str) -> None:
        (self.config_home / "vigil" / "config.toml").write_text(text)

    def run(self, *argv: str) -> tuple[int, str]:
        code = cli.main(["doctor", *argv])
        return code, self.capsys.readouterr().out

    def checks(self) -> dict[str, doctor.Check]:
        code, out = self.run("--json")
        data = json.loads(out)
        assert data["ok"] is (code == 0)
        return {c["id"]: doctor.Check(**c) for c in data["checks"]}


@pytest.fixture
def healthy(
    vigil_env: VigilEnv,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Doctor:
    return Doctor(vigil_env, tmp_path, monkeypatch, capsys)


def test_everything_fine_exits_0(healthy: Doctor) -> None:
    code, out = healthy.run()
    assert code == 0
    assert "PROBLEM" not in out and "warning" not in out
    lines = out.splitlines()
    assert lines[0].startswith("ok") and "Python 3." in lines[0]
    assert any("claude 2.1.312" in line and "--bg: yes, attach: yes" in line for line in lines)
    assert any("Resume opens xterm" in line for line in lines)
    assert any("answered by vigil 0.1.0" in line for line in lines)


def test_json_has_every_check_as_data(healthy: Doctor) -> None:
    code, out = healthy.run("--json")
    data = json.loads(out)
    assert code == 0 and data["ok"] is True
    assert [c["id"] for c in data["checks"]] == [
        "python",
        "vigil",
        "claude",
        "claude_home",
        "drift",
        "watcher",
        "index",
        "config",
        "display",
        "terminal",
        "port",
        "autostart",
        "containment",
    ]
    assert all(set(c) == {"id", "status", "message", "fix"} for c in data["checks"])
    assert {c["status"] for c in data["checks"]} == {"ok"}


def test_doctor_changes_nothing(healthy: Doctor) -> None:
    def snapshot() -> dict[str, tuple[int, float]]:
        return {
            str(p): (p.stat().st_size, p.stat().st_mtime)
            for p in healthy.tmp_path.rglob("*")
            if p.is_file() and ".calls" not in p.parts
        }

    before = snapshot()
    assert healthy.run()[0] == 0
    assert snapshot() == before
    assert not (healthy.tmp_path / "xdg_data").exists()  # the index was not even created


# Each check, passing and failing -----------------------------------------------------------


def test_python_too_old(healthy: Doctor) -> None:
    healthy.monkeypatch.setattr(doctor, "_MIN_PYTHON", (3, 99))
    check = healthy.checks()["python"]
    assert check.status == "problem" and check.fix and "3.14" in check.message + check.fix
    assert healthy.run()[0] == 1


def test_vigil_folder_not_on_path_is_a_warning(healthy: Doctor) -> None:
    healthy.monkeypatch.setenv("PATH", str(healthy.env.bin.directory))
    check = healthy.checks()["vigil"]
    assert check.status == "warning"
    assert check.fix is not None and f'export PATH="{healthy.vigil.parent}:$PATH"' in check.fix
    assert healthy.run()[0] == 0  # a warning is not a problem


def test_vigil_not_found_is_a_warning(healthy: Doctor) -> None:
    healthy.monkeypatch.setattr(setup, "vigil_executable", lambda: None)
    assert healthy.checks()["vigil"].status == "warning"


def test_claude_missing_is_a_problem(healthy: Doctor) -> None:
    (healthy.env.bin.directory / "claude").unlink()
    code, out = healthy.run()
    assert code == 1
    assert "claude was not found on PATH" in out and "fix:" in out


def test_claude_that_will_not_run_is_a_problem(healthy: Doctor) -> None:
    healthy.env.bin.install("claude", exit_code=1)
    check = healthy.checks()["claude"]
    assert check.status == "problem" and "--version" in check.message


def test_claude_without_bg_or_attach_is_a_warning(healthy: Doctor) -> None:
    healthy.env.bin.install("claude", stdout=CLAUDE_OLD)
    check = healthy.checks()["claude"]
    assert check.status == "warning"
    assert "--bg: no, attach: no" in check.message
    assert healthy.run()[0] == 0


def test_claude_home_missing_and_unreadable(healthy: Doctor) -> None:
    gone = healthy.tmp_path / "gone"
    healthy.config(f'claude_home = "{gone}"\n')
    check = healthy.checks()["claude_home"]
    assert check.status == "problem" and "does not exist" in check.message
    gone.mkdir()
    gone.chmod(0)
    try:
        if os.access(gone, os.R_OK):  # running as someone who ignores modes
            pytest.skip("permissions are not enforced")
        check = healthy.checks()["claude_home"]
        assert check.status == "problem" and "not readable" in check.message
    finally:
        gone.chmod(stat.S_IRWXU)
    assert healthy.checks()["claude_home"].status == "ok"


def test_index_folder_unwritable_is_a_problem(healthy: Doctor) -> None:
    data = healthy.tmp_path / "xdg_data"
    data.mkdir()
    data.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(data, os.W_OK):
            pytest.skip("permissions are not enforced")
        check = healthy.checks()["index"]
        assert check.status == "problem" and check.fix
        assert healthy.run()[0] == 1
    finally:
        data.chmod(stat.S_IRWXU)
    assert healthy.checks()["index"].status == "ok"


def test_existing_index_is_checked_itself(healthy: Doctor) -> None:
    index = healthy.env.index
    index.parent.mkdir(parents=True)
    index.write_text("")
    index.chmod(stat.S_IRUSR)
    try:
        if os.access(index, os.W_OK):
            pytest.skip("permissions are not enforced")
        assert healthy.checks()["index"].status == "problem"
    finally:
        index.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_broken_config_is_a_problem_line_not_the_end_of_the_run(healthy: Doctor) -> None:
    healthy.config("nope = 1\n")
    code, out = healthy.run()
    assert code == 1
    assert "the config does not load: unknown config key: nope" in out
    assert "Python 3." in out and "claude 2.1.312" in out  # the other checks still ran
    assert "not checked: the config did not load" in out
    assert "using the defaults" in out


def test_broken_toml_is_reported_too(healthy: Doctor) -> None:
    healthy.config("this is not toml\n")
    check = healthy.checks()["config"]
    assert check.status == "problem" and "cannot read config" in check.message


def test_other_commands_still_stop_on_a_broken_config(
    healthy: Doctor, capsys: pytest.CaptureFixture[str]
) -> None:
    healthy.config("nope = 1\n")
    assert cli.main(["ls"]) == 2
    assert "unknown config key: nope" in capsys.readouterr().err


def test_commands_load_the_config_unless_they_say_otherwise() -> None:
    others = [c for c in cli.COMMANDS if c.name != "doctor"]
    assert not any(getattr(c, "loads_own_config", False) for c in others)
    assert doctor.COMMAND.loads_own_config is True


def test_no_config_file_is_fine(healthy: Doctor) -> None:
    (healthy.config_home / "vigil" / "config.toml").unlink()
    assert healthy.checks()["config"].status == "ok"


def test_no_display_is_a_warning_and_names_why_no_terminal(healthy: Doctor) -> None:
    healthy.monkeypatch.delenv("DISPLAY")
    checks = healthy.checks()
    assert checks["display"].status == "warning"
    assert checks["terminal"].status == "warning"
    assert "no display" in checks["terminal"].message
    assert healthy.run()[0] == 0


def test_display_without_a_terminal_says_so(healthy: Doctor) -> None:
    (healthy.env.bin.directory / "xterm").unlink()
    check = healthy.checks()["terminal"]
    assert check.status == "warning" and "none of the known ones" in check.message


def test_a_configured_terminal_is_used(healthy: Doctor) -> None:
    healthy.config('[resume]\nterminal_command = "myterm -e {attach}"\n')
    assert "Resume opens myterm" in healthy.checks()["terminal"].message


def test_a_terminal_template_that_will_not_split_is_a_problem(healthy: Doctor) -> None:
    healthy.config('[resume]\nterminal_command = "term \\"{attach}"\n')
    check = healthy.checks()["terminal"]
    assert check.status == "problem" and "terminal_command" in check.message


def test_port_free_and_port_taken(healthy: Doctor) -> None:
    healthy.port(Health("free"))
    check = healthy.checks()["port"]
    assert check.status == "ok" and "is free" in check.message
    healthy.port(Health("other"))
    check = healthy.checks()["port"]
    assert check.status == "problem" and check.fix and "`port`" in check.fix
    assert healthy.run()[0] == 1


def test_the_configured_port_is_the_one_asked(healthy: Doctor) -> None:
    asked: list[int] = []

    def probe(port: int, timeout: float = 1.0) -> Health:
        asked.append(port)
        return UP

    healthy.config("port = 7801\n")
    healthy.monkeypatch.setattr(setup, "probe_health", probe)
    healthy.run()
    assert asked == [7801]


# The autostart entry or service ------------------------------------------------------------


def test_no_startup_entry_is_a_warning(healthy: Doctor) -> None:
    setup.entry_path("autostart", healthy.config_home).unlink()
    check = healthy.checks()["startup"]
    assert check.status == "warning" and check.fix == "Run `vigil setup`."
    assert healthy.run()[0] == 0


def test_entry_whose_path_is_gone_is_a_problem(healthy: Doctor) -> None:
    healthy.installed("/nowhere/bin/vigil")
    check = healthy.checks()["autostart"]
    assert check.status == "problem" and "does not exist" in check.message
    assert check.fix is not None and "vigil setup" in check.fix
    assert healthy.run()[0] == 1


def test_entry_with_a_bare_command_is_a_warning(healthy: Doctor) -> None:
    healthy.installed("vigil")
    check = healthy.checks()["autostart"]
    assert check.status == "warning" and "without a folder" in check.message


def test_quoted_path_with_a_space(healthy: Doctor) -> None:
    spaced = healthy.tmp_path / "a b" / "vigil"
    spaced.parent.mkdir()
    spaced.write_text("#!/bin/sh\n")
    spaced.chmod(0o755)
    healthy.installed(f'"{spaced}"')
    assert healthy.checks()["autostart"].status == "ok"


def test_systemd_unit_written_by_setup_is_checked(healthy: Doctor) -> None:
    unit = setup.entry_path("systemd", healthy.config_home)
    unit.parent.mkdir(parents=True)
    unit.write_text(setup.render("systemd", healthy.vigil, None, healthy.home))
    assert healthy.checks()["systemd"].status == "ok"
    unit.write_text(setup.render("systemd", Path("/nowhere/vigil"), None, healthy.home))
    assert healthy.checks()["systemd"].status == "problem"


def test_systemd_unit_with_percent_h(healthy: Doctor) -> None:
    unit = setup.entry_path("systemd", healthy.config_home)
    unit.parent.mkdir(parents=True)
    unit.write_text(setup.template("systemd"))  # ExecStart=%h/.local/bin/vigil serve
    healthy.monkeypatch.setenv("HOME", str(healthy.home))
    assert healthy.checks()["systemd"].status == "ok"
    assert str(healthy.home) in healthy.checks()["systemd"].message


def test_openrc_script_and_its_conf_override(healthy: Doctor) -> None:
    script = setup.entry_path("openrc", healthy.config_home)
    script.parent.mkdir(parents=True)
    script.write_text(setup.render("openrc", Path("/nowhere/vigil"), None, healthy.home))
    check = healthy.checks()["openrc"]
    assert check.status == "problem" and "/nowhere/vigil" in check.message
    conf = healthy.config_home / "rc" / "conf.d" / "vigil"
    conf.parent.mkdir(parents=True)
    conf.write_text(f'vigil_bin="{healthy.vigil}"\n')
    assert healthy.checks()["openrc"].status == "ok"


def test_openrc_script_from_contrib_uses_home(healthy: Doctor) -> None:
    script = setup.entry_path("openrc", healthy.config_home)
    script.parent.mkdir(parents=True)
    script.write_text(setup.template("openrc"))
    healthy.monkeypatch.setenv("HOME", str(healthy.home))
    check = healthy.checks()["openrc"]
    assert check.status == "ok" and str(healthy.vigil) in check.message


def test_each_installed_entry_is_reported(healthy: Doctor) -> None:
    unit = setup.entry_path("systemd", healthy.config_home)
    unit.parent.mkdir(parents=True)
    unit.write_text(setup.render("systemd", healthy.vigil, None, healthy.home))
    assert {"autostart", "systemd"} <= set(healthy.checks())


def test_every_problem_line_says_how_to_fix_it(healthy: Doctor) -> None:
    (healthy.env.bin.directory / "claude").unlink()
    healthy.config(f'claude_home = "{healthy.tmp_path / "gone"}"\n')
    healthy.port(Health("other"))
    healthy.installed("/nowhere/vigil")
    code, out = healthy.run()
    assert code == 1
    lines = out.splitlines()
    problems = [i for i, line in enumerate(lines) if line.startswith("PROBLEM")]
    assert len(problems) == 4
    assert all(lines[i + 1].strip().startswith("fix:") for i in problems)


# The fleet store ---------------------------------------------------------------------------


def fleet_store(*events: Event) -> None:
    with contextlib.closing(open_store(fleet_path())) as conn:
        append(conn, events)


def with_hub(healthy: Doctor) -> None:
    token = healthy.tmp_path / "push-token"
    token.write_text("x" * 40)
    token.chmod(0o600)
    healthy.config(
        'machine = "desk"\n[fleet]\nenabled = true\n'
        f'[hub]\nurl = "https://hub.example.com"\ntoken_file = "{token}"\n'
    )


def test_no_fleet_store_is_not_mentioned_and_not_made(healthy: Doctor) -> None:
    with_hub(healthy)
    assert not [name for name in healthy.checks() if name.startswith("fleet")]
    assert not fleet_path().exists()


def test_a_large_fleet_store_is_a_warning(healthy: Doctor) -> None:
    fleet_store(make_event())
    check = healthy.checks()["fleet_size"]
    assert check.status == "ok" and str(fleet_path()) in check.message
    healthy.monkeypatch.setattr(doctor, "_FLEET_MAX_MB", 0.01)
    check = healthy.checks()["fleet_size"]
    assert check.status == "warning" and check.fix is not None and "VACUUM" in check.fix


def test_events_unsent_for_more_than_14_days_are_a_warning(healthy: Doctor) -> None:
    with_hub(healthy)
    fleet_store(make_event(at=T0), make_event(at=T0 + timedelta(days=3), record="r2"))
    config = load_config()

    def unsent(days: float) -> doctor.Check:
        checks = doctor._fleet(config, T0 + timedelta(days=days))
        (check,) = [check for check in checks if check.id == "fleet_unsent"]
        return check

    assert unsent(13.9).status == "ok" and unsent(13.9).message.endswith(": 2")
    late = unsent(15)
    assert late.status == "warning" and "2, the oldest from 15 days ago" in late.message
    with contextlib.closing(open_store(fleet_path())) as conn:
        set_cursor(conn, HUB, epoch(conn), 1)
    assert unsent(15).status == "ok"
    assert unsent(18).status == "warning"


def test_a_machine_with_no_hub_has_nothing_unsent(healthy: Doctor) -> None:
    healthy.config("[fleet]\nenabled = true\n")
    fleet_store(make_event(at=T0 - timedelta(days=99)))
    assert "fleet_unsent" not in healthy.checks()


def test_a_hub_reports_what_each_machine_has_stored(healthy: Doctor) -> None:
    healthy.config('mode = "hub"\n[[machines]]\nname = "desk"\n')
    fleet_store(make_event(), make_event(machine="laptop"))
    with contextlib.closing(open_store(fleet_path())) as conn, conn:
        for number in range(3):
            set_cursor(conn, "desk", f"e{number}", 1)
        conn.execute("UPDATE event_sizes SET bytes = 42000000 WHERE machine = 'desk'")
    files = sorted(fleet_path().parent.iterdir())
    check = healthy.checks()["fleet_machines"]
    assert sorted(fleet_path().parent.iterdir()) == files  # not even a log beside the store
    assert check.status == "ok" and check.message == (
        "events stored, of 100 MB for each machine: "
        "desk 42.0 MB (cursors: 3), laptop 0.0 MB (cursors: 0)"
    )
    with contextlib.closing(open_store(fleet_path())) as conn, conn:
        conn.execute("UPDATE event_sizes SET bytes = 100000000 WHERE machine = 'desk'")
        assert healthy.checks()["fleet_machines"].status == "ok"  # it is not committed
    check = healthy.checks()["fleet_machines"]
    assert check.status == "warning" and check.message.endswith("no more are taken from desk")
    assert check.fix is not None and "hub_mode.max_events_mb" in check.fix


def test_a_fleet_store_from_before_this_version_is_left_as_it_is(healthy: Doctor) -> None:
    healthy.config('mode = "hub"\n[[machines]]\nname = "desk"\n')
    fleet_path().parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(fleet_path())) as conn:
        conn.execute("CREATE TABLE cursors (machine TEXT)")
    before = fleet_path().read_bytes()
    check = healthy.checks()["fleet_events"]
    assert check.status == "warning" and "OperationalError" in check.message
    assert fleet_path().read_bytes() == before


@pytest.mark.parametrize(
    ("fstype", "forced", "says"),
    [
        ("9p", "", "polls the running sessions"),
        ("ext4", "false", "waits for file change notifications"),
        ("ext4", "1", "polls the whole projects folder"),
    ],
)
def test_the_watcher_line_says_the_mode_and_why(
    healthy: Doctor, fstype: str, forced: str, says: str
) -> None:
    table = healthy.tmp_path / "mountinfo"
    table.write_text(f"1 1 0:1 / / rw - {fstype} source rw\n")
    healthy.monkeypatch.setattr(mounts, "MOUNTINFO", table)
    healthy.monkeypatch.setenv("WATCHFILES_FORCE_POLLING", forced)
    check = healthy.checks()["watcher"]
    assert check.status == "ok"
    assert says in check.message and fstype in check.message


def hub_maps(*folders: Path, fleet: str = "enabled = true") -> str:
    return (
        'machine = "desk"\n[hub]\nurl = "https://hub.example.com"\n'
        f'token_file = "/srv/placeholder/token"\nmaps = {[str(one) for one in folders]}\n'
        f"[fleet]\n{fleet}\n"
    )


def test_what_the_hub_gets_of_the_map_is_said(healthy: Doctor) -> None:
    assert "hub_maps" not in healthy.checks()
    repo = healthy.tmp_path / "app"
    (repo / ".git").mkdir(parents=True)
    healthy.config(hub_maps(repo))
    check = healthy.checks()["hub_maps"]
    assert check.status == "ok" and str(repo) in check.message


def test_a_map_folder_that_is_no_repository_is_a_warning(healthy: Doctor) -> None:
    folder = healthy.tmp_path / "loose"
    folder.mkdir()
    healthy.config(hub_maps(folder, healthy.tmp_path / "missing"))
    check = healthy.checks()["hub_maps"]
    assert check.status == "warning"
    assert "loose" in check.message and "missing" in check.message and check.fix


@pytest.mark.parametrize("fleet", ["enabled = false", "enabled = true\ntouches = false"])
def test_a_map_without_touches_is_a_warning(healthy: Doctor, fleet: str) -> None:
    repo = healthy.tmp_path / "app"
    (repo / ".git").mkdir(parents=True)
    healthy.config(hub_maps(repo, fleet=fleet))
    check = healthy.checks()["hub_maps"]
    assert check.status == "warning" and "[fleet]" in (check.fix or "")


# vigil's own databases (more in tests/test_store_health.py).


def test_each_database_that_is_there_is_checked(healthy: Doctor) -> None:
    assert not [name for name in healthy.checks() if name.startswith("store")]
    fleet_store(make_event())
    check = healthy.checks()["store_fleet"]
    assert check.status == "ok" and str(fleet_path()) in check.message
    with contextlib.closing(open_store(fleet_path())) as conn:
        set_source(conn, "placeholder", 1, 1, 1)
    break_index(fleet_path(), "sources", "placeholder")
    before = fleet_path().read_bytes()
    checks = healthy.checks()
    assert checks["store_fleet"].status == "problem"
    assert fleet_path().read_bytes() == before
    code, out = healthy.run()
    assert code == 1 and "vigil doctor --repair" in out


def test_a_store_that_is_no_database_is_told_once(healthy: Doctor) -> None:
    with_hub(healthy)
    fleet_path().parent.mkdir(parents=True)
    fleet_path().write_bytes(b"placeholder" * 1000)
    checks = healthy.checks()
    assert checks["store_fleet"].status == "problem" and "fleet_events" not in checks


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_a_store_that_cannot_be_read_is_a_problem_but_not_damage(healthy: Doctor) -> None:
    fleet_store(make_event())
    fleet_path().chmod(0)
    check = healthy.checks()["store_fleet"]
    assert check.status == "problem" and "could not be checked" in check.message


# Containment (`vigil.delegate.sandbox`).

DELEGATE = '[server]\nloopback_actions = "login"\n[delegate]\nenabled = true\n'


def test_containment_is_tried_by_starting_a_sandbox_that_runs_true(healthy: Doctor) -> None:
    check = healthy.checks()["containment"]
    assert check.status == "ok" and "containment works" in check.message
    [worker], [fetch] = healthy.env.bin.calls("pasta"), healthy.env.bin.calls("bwrap")
    assert worker.argv[-2:] == fetch.argv[-2:] == ["--", "true"]


@pytest.mark.parametrize("name", ["bwrap", "pasta"])
def test_containment_without_its_programs(healthy: Doctor, name: str) -> None:
    (healthy.env.bin.directory / name).unlink()
    check = healthy.checks()["containment"]
    assert check.status == "warning" and "containment does not work here" in check.message
    assert name in check.message
    assert check.fix and "emerge --ask sys-apps/bubblewrap net-misc/passt" in check.fix
    assert "yours is off" in check.fix


def test_containment_that_does_not_start_is_a_problem_when_delegation_is_on(
    healthy: Doctor,
) -> None:
    healthy.config(DELEGATE)
    assert healthy.checks()["containment"].status == "ok"
    healthy.env.bin.install("pasta", exit_code=1)
    check = healthy.checks()["containment"]
    assert check.status == "problem" and "could not start" in check.message
    assert check.fix and "user namespaces" in check.fix and "yours is off" not in check.fix


def test_a_hub_does_not_try_containment(healthy: Doctor) -> None:
    healthy.config('mode = "hub"\n')
    assert "containment" not in healthy.checks()
    assert healthy.env.bin.calls("pasta") == []


def test_containment_is_not_tried_with_a_config_that_does_not_load(healthy: Doctor) -> None:
    healthy.config('port = "x"\n')
    assert "not checked" in healthy.checks()["containment"].message
    assert healthy.env.bin.calls("pasta") == []
