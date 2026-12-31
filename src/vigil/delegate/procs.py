"""What `/proc` says of a process: its parent, and when it started, which together with the boot
tells it from a later process with the same id."""

from pathlib import Path


def _fields(pid: int) -> list[str]:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    # The second field is the program's name in parentheses, which may hold anything.
    return stat.rpartition(")")[2].split()


def parent(pid: int) -> int | None:
    fields = _fields(pid)
    return int(fields[1]) if len(fields) > 1 else None


def started(pid: int) -> int | None:
    """When `pid` started, in clock ticks since the boot, or None when there is no such process."""
    fields = _fields(pid)
    return int(fields[19]) if len(fields) > 19 else None


def boot() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""
