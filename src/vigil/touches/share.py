"""Sends the map data of the repositories listed in `[hub] maps` to the hub (ADR 0019).

This is the one module that may read touches and send. What leaves the machine is made in `_uses`
and `_list`, and all of it goes through `_may_go`: paths that git lists in a listed repository, from
its top folder. git runs in no other repository, and nothing is said of any."""

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from vigil.fleet.feed import FleetFeed
from vigil.fleet.threads import in_thread
from vigil.harness import Touch
from vigil.maps import wire
from vigil.maps.store import MAX_STORED_BYTES
from vigil.push import HubPusher, PushError, refusal
from vigil.scrub import scrub
from vigil.touches import repository
from vigil.touches.store import utc_now
from vigil.touches.view import Lister, Repo, stored

log = logging.getLogger(__name__)

SEND_EVERY = 3.0
"""The least seconds between two messages, but for one that did not fit into the last."""
LIST_EVERY = 60.0
"""The least seconds between two looks at the files of a repository, or ten times what the last one
took when that is more."""
IDLE = 300.0
"""Seconds between two looks for touches when nothing tells of any."""
BACKOFF_START = 5.0
BACKOFF_MAX = 300.0
MAX_LISTING_BYTES = 3 * 1024 * 1024
"""Most that the list of files of one repository may take, so that a message has room for it."""
_ROOM = wire.MAX_BYTES - 64 * 1024
_CHECKED = 200_000
"""How many paths are remembered as fit to be sent or not."""

NOT_KEPT = "touches are not kept: [fleet] needs enabled = true, and no touches = false"
NOT_USED = "no agent has used a file in it in the last 24 hours"
NO_REPOSITORY = "it is not the top folder of a git repository"
OLD_HUB = "the hub does not take maps yet: upgrade it"

type _Key = tuple[str, str, str, str, int | None, int | None, bool | None]
"""What makes a use the one that the hub has: its call, its path, what it did, and how it ended."""


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


@dataclass(frozen=True, slots=True)
class _Listing:
    """The files of a repository that may be sent, as git last named them."""

    name: str
    """Stands for `files`."""
    files: tuple[tuple[str, int], ...]
    paths: frozenset[str]
    changed: tuple[str, ...]
    size: int


@dataclass(slots=True)
class _Shared:
    """A folder in the config."""

    folder: Path
    name: str
    repo: Repo | None = None
    problem: str | None = None
    """Why it is not sent, when something is wrong with it."""
    listing: _Listing | None = None
    list_at: float = float("-inf")
    """When its files may be listed again."""
    listed_for: _Key | None = None
    """The last touch when they were listed."""


@dataclass(frozen=True, slots=True)
class _Held:
    """What the hub has of a repository."""

    listing: str
    changed: tuple[str, ...]
    uses: frozenset[_Key]


@dataclass(slots=True)
class _Letter:
    """A message, and what the hub has once it takes it."""

    repositories: list[dict[str, Any]] = field(default_factory=list)
    held: dict[str, _Held] = field(default_factory=dict)
    room: int = field(default_factory=lambda: _ROOM)
    is_news: bool = False
    is_cut: bool = False
    """Whether there is more to say than it had room for."""


def _key(touch: Touch, path: str) -> _Key:
    return (
        touch.harness,
        touch.call_id,
        path,
        touch.op,
        touch.first_line,
        touch.last_line,
        touch.ok,
    )


def _named(folders: Iterable[Path], home: str) -> list[_Shared]:
    """The folders with a name for each: its own, and a number when it is not the first with it.
    The home folder is `~`, as in the events: its own name is the login name."""
    found: list[_Shared] = []
    taken: dict[str, int] = {}
    for folder in folders:
        name = "~" if str(folder) == home else folder.name
        taken[name] = count = taken.get(name, 0) + 1
        found.append(_Shared(folder, name if count == 1 else f"{name} ({count})"))
    return found


class MapSender:
    """Sends what changed since the hub last took a message, one message for each `step`. `folders`
    are the repositories to share, `store` the touch store, or None when touches are not kept, and
    `harnesses` what each tells of a file. With nothing to share it only tells the hub so, once,
    which then deletes what it has. One step runs at a time; `status` may be asked from any
    thread."""

    def __init__(
        self,
        folders: Sequence[Path],
        store: Path | None,
        harnesses: Mapping[str, str],
        pusher: HubPusher,
        *,
        home: str | None = None,
        clock: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._home = str(Path.home()) if home is None else home
        self._folders = _named(folders, self._home)
        self._store = store
        self._harnesses = dict(harnesses)
        self._pusher = pusher
        self._clock = clock
        self._monotonic = monotonic
        self._lister = Lister(monotonic)
        self._fit: dict[str, bool] = {}
        self._others: set[Path] = set()
        """Worktrees that belong to no folder in the config."""
        self._look_at = float("-inf")
        """When the worktrees may be asked for again."""
        self._wake = IDLE
        self._base: str | None = None
        self._held: dict[str, _Held] = {}
        self._backoff = 0.0
        self._error: str | None = None
        self._logged: set[str] = set()

    @property
    def retry_in(self) -> float:
        """Seconds to wait after a failure; 0 when there was none."""
        return self._backoff

    def status(self) -> dict[str, Any]:
        """What `GET /api/v1/health` says: the names of what the hub has, what is not sent and why,
        and why the last message failed."""
        shared = self._held.keys()
        otherwise = NOT_KEPT if self._store is None else self._error or NOT_USED
        return {
            "shared": sorted(shared),
            "not_shared": [
                {"name": one.name, "reason": one.problem or otherwise}
                for one in self._folders
                if one.name not in shared
            ],
            "last_error": self._error,
        }

    def step(self) -> float:
        """Send a message when there is something to say, and return the seconds until there can be
        more when nothing tells of any. It never raises."""
        try:
            return self._step()
        except PushError as error:
            return self._failed(str(error))
        except Exception as error:  # its text can hold a path
            return self._failed(f"the map could not be read ({type(error).__name__})")

    def _step(self) -> float:
        now = self._monotonic()
        letter = _Letter()
        self._wake = IDLE
        used = self._used(now)
        wake = self._wake
        for one, touches in used:
            wake = min(wake, self._list(one, touches, now))
            if one.listing is not None:
                self._write(letter, one, one.listing, touches)
        # A message without a base says it all, also that there is nothing.
        is_news = letter.is_news or self._base is None or letter.held.keys() != self._held.keys()
        if is_news:
            self._send(letter)
        if self._backoff:
            return self._backoff
        return 0.0 if letter.is_cut or self._base is None else wake

    # What to say.

    def _used(self, now: float) -> list[tuple[_Shared, list[Touch]]]:
        """The folders in whose repository an agent used a file in the last day, with the touches
        there, the last one first."""
        touches = [] if self._store is None or not self._folders else self._touches()
        if not touches:
            return []
        self._lister.begin()
        self._find(now, touches)
        by_top = {
            top: one for one in self._folders if one.repo is not None for top in one.repo.roots
        }
        used: dict[str, list[Touch]] = {}
        for touch in reversed(touches):
            top = self._lister.top_of(touch.path)
            if top is not None and (one := by_top.get(top)) is not None:
                used.setdefault(one.name, []).append(touch)
        return [(one, used[one.name]) for one in self._folders if one.name in used]

    def _touches(self) -> list[Touch]:
        assert self._store is not None
        return stored(self._store, self._clock())

    def _find(self, now: float, touches: Iterable[Touch]) -> None:
        """Ask git for the worktrees of the listed repositories: at first, and when a touch is in a
        folder that has not been seen, which may be a new one of theirs."""
        known = {top for one in self._folders if one.repo is not None for top in one.repo.roots}
        tops = {self._lister.top_of(touch.path) for touch in touches} - {None}
        if not tops - known - self._others:
            return
        if now < self._look_at:
            self._wake = self._look_at - now
            return
        self._look_at = now + LIST_EVERY
        mains: dict[Path, str] = {}
        for one in self._folders:
            one.repo, one.problem = self._repository(one)
            if one.repo is None:
                continue
            first = mains.setdefault(one.repo.main, one.name)
            if first != one.name:
                one.repo, one.problem = None, f"it is the same repository as {first}"
        ours = {top for one in self._folders if one.repo is not None for top in one.repo.roots}
        self._others = {top for top in tops if top is not None} - ours

    def _repository(self, one: _Shared) -> tuple[Repo | None, str | None]:
        if not wire.is_name(one.name) or scrub(one.name, self._home) != one.name:
            return None, "its folder's name cannot be sent"
        folder = Path(os.path.realpath(one.folder))
        if not os.path.lexists(folder / ".git"):
            return None, NO_REPOSITORY
        try:
            roots = repository.worktrees(folder)
        except repository.GitError:
            return None, "git could not read it"
        # The folder as the config names it can be a link, and a touch can be named by it.
        return Repo(one.name, roots[0], tuple(dict.fromkeys((*roots, one.folder)))), None

    def _may_go(self, path: str) -> bool:
        """Whether the hub may know `path`, which git lists. One that the scrubber would change is
        not sent in another form, but not at all."""
        fits = self._fit.get(path)
        if fits is None:
            if len(self._fit) >= _CHECKED:
                self._fit.clear()
            fits = self._fit[path] = wire.is_path(path) and scrub(path, self._home) == path
        return fits

    def _list(self, one: _Shared, touches: Sequence[Touch], now: float) -> float:
        """List the files of a repository, when an agent used one since the last time. Returns the
        seconds until it should be asked again."""
        assert one.repo is not None
        last = _key(touches[0], touches[0].path)
        if one.listed_for == last:
            return IDLE
        if now < one.list_at:
            return one.list_at - now
        tops = self._lister.tops(one.repo, touches)
        found = self._lister.files(dict.fromkeys(Path(os.path.realpath(top)) for top in tops))
        one.list_at = self._monotonic() + max(LIST_EVERY, 10 * (self._monotonic() - now))
        one.listed_for = last
        one.listing = None
        if found is None:
            one.problem = "git could not list its files"
            return IDLE
        files = tuple(sorted((path, size) for path, size in found[0] if self._may_go(path)))
        paths = frozenset(path for path, _ in files)
        changed = tuple(sorted(path for path in found[1] if path in paths))
        text = json.dumps(files, ensure_ascii=False).encode()
        size = len(text) + _size(changed)
        others = sum(
            other.listing.size
            for other in self._folders
            if other is not one and other.listing is not None
        )
        if len(files) > wire.MAX_FILES:
            one.problem = f"it has {len(files):,} files, and at most {wire.MAX_FILES:,} are sent"
        elif size > MAX_LISTING_BYTES or size + others > MAX_STORED_BYTES:
            one.problem = "its list of files is too large"
        else:
            one.problem = None
            one.listing = _Listing(hashlib.sha256(text).hexdigest(), files, paths, changed, size)
        return IDLE

    def _write(
        self, letter: _Letter, one: _Shared, listing: _Listing, touches: Sequence[Touch]
    ) -> None:
        """Put what the hub does not have of a repository into `letter`, as far as it has room."""
        held = self._held.get(one.name)
        entry: dict[str, Any] = {
            "name": one.name,
            "listing": listing.name,
            "files": None,
            "changed": None,
            "uses": [],
        }
        if held is None or held.listing != listing.name:
            if listing.size > letter.room:
                letter.is_cut = True
                if held is not None:  # named, or the hub would delete it
                    letter.repositories.append(entry | {"listing": held.listing})
                    letter.held[one.name] = held
                return
            entry["files"] = listing.files
        if held is None or held.changed != listing.changed:
            entry["changed"] = listing.changed
        if entry["files"] is not None or entry["changed"] is not None:
            letter.room -= listing.size
            letter.is_news = True
        known = frozenset[_Key]() if held is None else held.uses
        kept: set[_Key] = set()
        is_full = False
        for touch, path in self._uses(one, listing, touches):
            key = _key(touch, path)
            if key in known:
                kept.add(key)
                continue
            if is_full or len(entry["uses"]) >= wire.MAX_USES:
                is_full = letter.is_cut = True
                continue
            use = self._use(one, touch, path)
            size = _size(use)
            if not wire.is_use(use):
                continue
            if size > letter.room:
                is_full = letter.is_cut = True
                continue
            letter.room -= size
            letter.is_news = True
            entry["uses"].append(use)
            kept.add(key)
        letter.repositories.append(entry)
        letter.held[one.name] = _Held(listing.name, listing.changed, frozenset(kept))

    def _uses(
        self, one: _Shared, listing: _Listing, touches: Iterable[Touch]
    ) -> Iterable[tuple[Touch, str]]:
        """The touches that may be sent, each with the path that git lists its file by."""
        assert one.repo is not None
        for touch in touches:
            path = repository.in_repository(touch.path, one.repo.roots)
            if path is not None and path in listing.paths:
                yield touch, path

    def _use(self, one: _Shared, touch: Touch, path: str) -> list[Any]:
        assert one.repo is not None
        return [
            touch.ts.isoformat(),
            touch.harness,
            touch.run,
            touch.call_id,
            path,
            touch.op,
            touch.first_line,
            touch.last_line,
            touch.ok,
            self._lister.lines(touch.path, path, one.repo),
        ]

    # Saying it.

    def _send(self, letter: _Letter) -> None:
        message = {
            "format": wire.FORMAT,
            "base": self._base,
            "harnesses": self._harnesses,
            "repositories": letter.repositories,
        }
        body = json.dumps(message, ensure_ascii=False).encode()
        status, answer = self._pusher.exchange_json("POST", "map", body)
        base = answer.get("base")
        if status == 200 and isinstance(base, str):
            self._base, self._held = base, letter.held
            self._backoff, self._error = 0.0, None
            return
        was_first = self._base is None
        self._forget()
        if status == 409 and not was_first:
            return  # the next message has everything
        if status == 404:
            if not self._folders:
                self._base = ""  # it has nothing to delete
                return
            self._failed(OLD_HUB)
            self._backoff = BACKOFF_MAX
        elif status == 200:
            self._failed("the hub's answer to the map makes no sense")
        else:
            self._failed(refusal(status, self._pusher.machine))

    def _forget(self) -> None:
        """Begin again with the next message."""
        self._base, self._held = None, {}

    def _failed(self, reason: str) -> float:
        self._backoff = min(self._backoff * 2, BACKOFF_MAX) if self._backoff else BACKOFF_START
        self._error = reason
        # With nothing to share, the pushes to the same hub say what is wrong with it.
        if self._folders and reason not in self._logged:
            self._logged.add(reason)
            log.warning("maps: sending to the hub: %s", reason)
        return self._backoff


async def run(sender: MapSender, feed: FleetFeed) -> None:
    """Send until cancelled: a step, then a wait until `feed` tells of new events, whose touches are
    stored with them, or for the time the step asks for."""
    while True:
        seen, began = feed.cursor, time.monotonic()
        wait = await in_thread(sender.step)
        if sender.retry_in:
            await asyncio.sleep(sender.retry_in)
        elif wait:
            await feed.wait(seen, wait)
            await asyncio.sleep(max(0.0, began + SEND_EVERY - time.monotonic()))
