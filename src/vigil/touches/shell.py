"""Which files a shell command read, searched, or removed.

This is not a shell. It knows a few plain forms and gives up on the rest, because a wrong mark is
worse than none. The command and its output are parsed in memory: what is returned holds paths and
line numbers and nothing else. It is a port of `src/shell.ts` of SDNick484/codemap, and both are
held to the same cases (`tests/fixtures/map/shell.json`)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

MAX_COMMAND = 10_000
"""The longest command that is looked at, in characters."""
MAX_OUTPUT_LINES = 2_000
"""How many lines of a search's output are looked at."""

ShellOp = Literal["read", "search", "delete"]


class Span(NamedTuple):
    """Lines of a file. -5 is the fifth from its end, and a `last` of None is its end."""

    first: int
    last: int | None


@dataclass(frozen=True, slots=True)
class Access:
    """One use of a file by a command that succeeded."""

    path: str
    """As the command gives it, joined to any `cd` before it in the command."""
    op: ShellOp
    first: int | None
    """The first line, or -5 for the fifth from the end; None when no lines are known."""
    last: int | None
    """The last line; None for the end of the file."""


_Joint = Literal[";", "&&", "||", "&"]
_WHOLE = Span(1, None)


@dataclass(slots=True)
class _Word:
    text: str
    plain: bool = True


@dataclass(slots=True)
class _Stage:
    words: list[_Word] = field(default_factory=list)
    unsure: bool = False
    redirected: bool = False

    @property
    def name(self) -> str:
        return self.words[0].text if self.words else ""


@dataclass(slots=True)
class _Pipeline:
    """Commands joined by pipes, and what stands before and after them."""

    stages: list[_Stage]
    before: _Joint
    after: _Joint


class _GiveUp(Exception):
    """Syntax that can run a command any number of times, or none."""


class _Parser:
    def __init__(self, command: str) -> None:
        self.command = command
        self.pipelines: list[_Pipeline] = []
        self.stages: list[_Stage] = []
        self.stage = _Stage()
        self.word: _Word | None = None
        self.before: _Joint = ";"
        self.target: str | None = None
        """When the next word is where a `>` goes to: the file descriptor that goes there."""

    def end_word(self) -> None:
        if self.word is None:
            return
        if self.target is None:
            self.stage.words.append(self.word)
        elif self.target != "2":
            self.stage.redirected = True
        self.target = None
        self.word = None

    def end_stage(self) -> None:
        self.end_word()
        if self.stage.words or self.stage.unsure or self.stage.redirected:
            self.stages.append(self.stage)
        self.stage = _Stage()

    def end_pipeline(self, after: _Joint) -> None:
        self.end_stage()
        if self.stages:
            self.pipelines.append(_Pipeline(self.stages, self.before, after))
            self.before = after
        elif after != ";":
            self.before = after
        self.stages = []

    def add(self, text: str, *, plain: bool = True) -> None:
        if self.word is None:
            self.word = _Word("")
        self.word.text += text
        self.word.plain = self.word.plain and plain

    def at(self, index: int) -> str:
        return self.command[index : index + 1]

    def expands(self, index: int) -> bool:
        """Whether the `$` at `index` stands for something else."""
        return re.match(r"[\w{@*#?!$-]", self.at(index + 1), re.ASCII) is not None

    def quoted(self, index: int) -> int:
        """Read the double-quoted text that starts at `index`. Returns where it ends."""
        self.add("")
        index += 1
        while (char := self.at(index)) != '"':
            following = self.at(index + 1)
            if char in ("", "`") or (char == "$" and following == "("):
                raise _GiveUp
            if char == "\\" and following and following in '"\\$`\n':
                index += 1
                if following != "\n":
                    self.add(following)
            else:
                if char == "$" and self.expands(index):
                    self.stage.unsure = True
                self.add(char)
            index += 1
        return index

    def redirect(self, index: int) -> int:
        """Read the `>` at `index`. Returns where it ends."""
        descriptor = "1"
        if self.word is not None and re.fullmatch(r"[0-9]", self.word.text):
            descriptor = self.word.text
            self.word = None
        else:
            self.end_word()
        self.target = descriptor
        if self.at(index + 1) == ">":
            index += 1
        if self.at(index + 1) == "&":
            index += 1
        return index

    def parse(self) -> list[_Pipeline]:
        index = 0
        while index < len(self.command):
            index = self.step(index) + 1
        self.end_pipeline(";")
        return self.pipelines

    def step(self, index: int) -> int:
        """Read what starts at `index`. Returns the index of its last character."""
        char, following = self.command[index], self.at(index + 1)
        match char:
            case "'":
                end = self.command.find("'", index + 1)
                if end == -1:
                    raise _GiveUp
                self.add(self.command[index + 1 : end])
                return end
            case '"':
                return self.quoted(index)
            case "\\":
                if not following:
                    raise _GiveUp
                if following != "\n":
                    self.add(following)
                return index + 1
            case "`" | "(" | ")":
                raise _GiveUp
            case "$":
                if following and following in "('\"":
                    raise _GiveUp
                if self.expands(index):
                    self.stage.unsure = True
                self.add("$")
            case " " | "\t":
                self.end_word()
            case "\n" | ";":
                self.end_pipeline(";")
            case "#" if self.word is None:
                end = self.command.find("\n", index)
                return len(self.command) if end == -1 else end - 1
            case "|" if following == "|":
                self.end_pipeline("||")
                return index + 1
            case "|":
                self.end_stage()
                return index + 1 if following == "&" else index
            case "&" if following == ">":
                self.end_word()
                self.target = "1"
                return index + (2 if self.at(index + 2) == ">" else 1)
            case "&" if following == "&":
                self.end_pipeline("&&")
                return index + 1
            case "&":
                self.end_pipeline("&")
            case "<":
                if following == "<":
                    raise _GiveUp
                self.end_word()
                self.stage.unsure = True
            case ">":
                return self.redirect(index)
            case _:
                self.add(char, plain=char not in "*?[]{}~")
        return index


_KEYWORDS = frozenset(
    "for while until if then else elif fi do done case esac select function { } ! [[ time "
    "coproc".split()
)
_QUIET = frozenset({"cd", "echo", "printf", "pwd", "true", ":"})
"""Commands that print nothing that reads as a match, and do not fail."""
_SEARCHERS = frozenset({"rg", "grep", "egrep", "fgrep"})
_KEEPS_LINES = frozenset({"head", "tail", "sort", "uniq", "grep", "cat"})
"""After one of these, a line of a search's output is still a whole line of it."""


class _Args(NamedTuple):
    flags: list[str]
    operands: list[_Word]


_NONE = re.compile(r"(?!)")


def _options(
    words: Sequence[_Word], alone: re.Pattern[str], with_value: re.Pattern[str] = _NONE
) -> _Args | None:
    """The options and the operands of `words`, or None for an option neither pattern knows."""
    args = _Args([], [])
    index = 0
    while index < len(words):
        text = words[index].text
        if text == "--":
            args.operands.extend(words[index + 1 :])
            break
        if not text.startswith("-") or text == "-":
            args.operands.append(words[index])
        elif with_value.fullmatch(text):
            index += 1
            if index == len(words):
                return None
            args.flags.extend((text, words[index].text))
        elif alone.fullmatch(text):
            args.flags.append(text)
        else:
            return None
        index += 1
    return args


class _Reader(NamedTuple):
    """The lines a command lets through, and the files it names."""

    spans: list[Span]
    operands: list[_Word]


_CAT = re.compile(r"-[nAbsvetET]+")
_NL = re.compile(r"-[bwns].+")
_NL_VALUE = re.compile(r"-[bwns]")
_CUT = re.compile(r"-[bcdfs].*")
_CUT_VALUE = re.compile(r"-[bcdf]")
# No file has a billion lines, and Python does not turn a number of any length into an int.
_ENDS = re.compile(r"-([0-9]{1,9}|n\+?[0-9]{1,9}|[qv]|-lines=\+?[0-9]{1,9})")
_ENDS_VALUE = re.compile(r"-n|--lines")
_SED = re.compile(r"-(n|E|r|nE|nr|En|rn)")
_SED_VALUE = re.compile(r"-(e|ne)")
_SED_RANGE = re.compile(r"\s*([0-9]{1,9})(?:,(\+?)([0-9]{1,9}|\$))?\s*p\s*", re.ASCII)
_SED_LAST = re.compile(r"\s*\$\s*p\s*", re.ASCII)
_SED_NOTHING = re.compile(r"\s*([0-9]+\s*q\s*)?", re.ASCII)


def _reader(name: str, words: Sequence[_Word]) -> _Reader | None:
    match name:
        case "cat":
            args = _options(words, _CAT)
        case "nl":
            args = _options(words, _NL, _NL_VALUE)
        case "cut":
            # Shortens lines and drops none. On a file of its own it shows too little to be a read.
            args = _options(words, _CUT, _CUT_VALUE)
            if args is not None and args.operands:
                return None
        case "head" | "tail":
            return _head_or_tail(name, words)
        case "sed":
            return _sed(words)
        case _:
            return None
    return None if args is None else _Reader([_WHOLE], args.operands)


def _head_or_tail(name: str, words: Sequence[_Word]) -> _Reader | None:
    args = _options(words, _ENDS, _ENDS_VALUE)
    if args is None:
        return None
    lines = "10"
    for flag in args.flags:
        if found := re.search(r"(?<![0-9])\+?[0-9]{1,9}\Z", flag):
            lines = found[0]
        elif flag not in ("-n", "--lines", "-q", "-v"):
            return None
    # `-n -5`: all but the last five
    if "-n" in args.flags and any(re.fullmatch(r"-[0-9]+", flag) for flag in args.flags):
        return None
    count = int(lines)
    if count == 0:
        return None
    from_top = lines.startswith("+")
    if name == "head":
        return None if from_top else _Reader([Span(1, count)], args.operands)
    return _Reader([Span(count if from_top else -count, None)], args.operands)


def _sed(words: Sequence[_Word]) -> _Reader | None:
    args = _options(words, _SED, _SED_VALUE)
    if args is None or not any(re.match(r"-\w*n", flag, re.ASCII) for flag in args.flags):
        return None
    before = ["", *args.flags]
    scripts = [
        flag for flag, option in zip(args.flags, before, strict=False) if option in ("-e", "-ne")
    ]
    operands = args.operands
    if not scripts:
        scripts = [operands[0].text] if operands else [""]
        operands = operands[1:]
    spans: list[Span] = []
    for piece in re.split(r"[;\n]", ";".join(scripts)):
        if found := _SED_RANGE.fullmatch(piece):
            first, end = int(found[1]), found[3]
            if end == "$":
                spans.append(Span(first, None))
            else:
                # A range that ends before it starts is its first line.
                last = first if end is None else int(end) + (first if found[2] else 0)
                spans.append(Span(first, max(first, last)))
        elif _SED_LAST.fullmatch(piece):
            spans.append(Span(-1, None))
        elif not _SED_NOTHING.fullmatch(piece):
            return None
    # With several files, sed counts on from one to the next.
    return _Reader(spans, operands) if spans and len(operands) < 2 else None


def _within(outer: Span, inner: Span) -> Span | None:
    """The lines `inner` of a stream that is itself the lines `outer` of a file."""
    if inner.first < 0:
        return inner if outer == _WHOLE else None
    if outer.first < 0:
        return outer if inner == _WHOLE else None
    shift = outer.first - 1
    first = inner.first + shift
    ends = [end for end in (outer.last, inner.last and inner.last + shift) if end is not None]
    last = min(ends) if ends else None
    return None if last is not None and last < first else Span(first, last)


class _Search(NamedTuple):
    operands: list[_Word]
    lists_files: bool
    has_numbers: bool


_SEARCH = re.compile(
    r"-[A-Za-z]*[ABCm][0-9]+|-[abcEFGHhiIlLnoPqrRsSuUvwxz0]+|-[0-9]+"
    r"|--(include|exclude|exclude-dir|glob|type|type-not|context|after-context|before-context"
    r"|max-count|max-depth|color|colors|sort|iglob)=.*"
    r"|--(ignore-case|line-number|files-with-matches|count|word-regexp|fixed-strings|no-heading"
    r"|hidden|no-ignore|smart-case|multiline|only-matching|invert-match|recursive|extended-regexp"
    r"|perl-regexp|no-messages|with-filename|no-filename|case-sensitive|pcre2|trim)"
)
_SEARCH_VALUE = re.compile(
    r"-[a-zA-Z]*[ABCefgmtTj]|--(regexp|file|glob|iglob|type|type-not|context|after-context"
    r"|before-context|max-count|max-depth|include|exclude|exclude-dir|sort|color|threads)"
)


def _search(words: Sequence[_Word]) -> _Search | None:
    args = _options(words, _SEARCH, _SEARCH_VALUE)
    if args is None:
        return None

    def has(letter: str, name: str) -> bool:
        return any(
            flag == f"--{name}" or (re.match(r"-[A-Za-z]", flag) is not None and letter in flag)
            for flag in args.flags
        )

    names_pattern = has("e", "regexp") or has("f", "file")
    return _Search(
        args.operands if names_pattern else args.operands[1:],
        lists_files=has("l", "files-with-matches"),
        has_numbers=has("n", "line-number"),
    )


def printed_matches(
    stdout: str,
    only_file: str | None = None,
    *,
    lists_files: bool = False,
    has_numbers: bool = False,
) -> list[Access]:
    """The matches a search printed: `path:12:text`, `12:text` for one named file, `path:text`, or
    `path`."""
    lines: dict[str, list[int]] = {}
    for line in stdout.split("\n", MAX_OUTPUT_LINES)[:MAX_OUTPUT_LINES]:
        path: str | None = None
        number: str | None = None
        if lists_files:
            path = line
        elif has_numbers:
            if only_file is not None and (found := re.match(r"([0-9]+):", line)):
                path, number = only_file, found[1]
            elif found := re.match(r"([^:]+):([0-9]+):", line):
                path, number = found[1], found[2]
        elif only_file is None and (found := re.match(r"([^:]+):", line)):
            path = found[1]
        if path:
            numbers = lines.setdefault(path, [])
            if number is not None and len(number) < 10:
                numbers.append(int(number))
    matches: list[Access] = []
    for path, numbers in lines.items():
        if not numbers:
            matches.append(Access(path, "search", None, None))
        first = last = 0
        for number_ in numbers:
            if last and number_ == last + 1:
                last = number_
                continue
            if last:
                matches.append(Access(path, "search", first, last))
            first = last = number_
        if last:
            matches.append(Access(path, "search", first, last))
    return matches


def _certain(pipelines: Sequence[_Pipeline]) -> list[bool | None]:
    """For each pipeline, whether it surely ran, given that the whole command succeeded. None for
    one in the background: of `cd a && b &` nothing is known, and the shell that goes on is still
    where it was."""
    count = len(pipelines)
    background = [False] * count
    to_the_end = [False] * count
    """Whether only `&&` follows. The last list decides the exit status, so then all of it ran."""
    for index in range(count - 1, -1, -1):
        after = pipelines[index].after
        is_last = index == count - 1
        goes_on = after in ("&&", "||") and not is_last
        background[index] = background[index + 1] if goes_on else after == "&"
        to_the_end[index] = is_last or (after == "&&" and to_the_end[index + 1])
    ran: list[bool | None] = []
    chained = safe = True
    """Of the list so far: whether it is joined by `&&` only, and whether none of it can fail."""
    for index, pipeline in enumerate(pipelines):
        if pipeline.before not in ("&&", "||"):
            chained = safe = True
            starts = True
        else:
            chained = chained and pipeline.before == "&&"
            starts = False
        sure = starts or (chained and (safe or to_the_end[index]))
        ran.append(None if background[index] else sure)
        name = pipeline.stages[0].name
        safe = safe and (
            name in _QUIET or name in _SEARCHERS or name in ("cat", "nl", "cut", "head", "tail")
        )
    return ran


class _Folder:
    """Where the shell is: what `cd` led to so far."""

    def __init__(self) -> None:
        self.path: str | None = ""
        """None once it is not known."""

    def place(self, path: str) -> str | None:
        if path.startswith("/"):
            return path
        return None if self.path is None else self.path + path

    def placed(self, words: Sequence[_Word]) -> list[str]:
        found = [
            self.place(word.text) for word in words if word.plain and word.text not in ("", "-")
        ]
        return [path for path in found if path is not None]

    def change(self, pipeline: _Pipeline, *, sure: bool) -> None:
        """Follow a `cd`, or lose the way."""
        stage = pipeline.stages[0]
        to = stage.words[1] if len(stage.words) == 2 else None
        known = (
            sure
            and to is not None
            and stage.name == "cd"
            and pipeline.after != "||"
            and len(pipeline.stages) == 1
            and not stage.unsure
            and to.plain
            and to.text != ""
            and not to.text.startswith("-")
        )
        path = self.place(to.text) if known and to is not None else None
        self.path = None if path is None else path.rstrip("/") + "/"


def accesses(command: str, stdout: str | None) -> list[Access]:
    """The files that `command`, which succeeded and printed `stdout`, got to, in the order it names
    them. `stdout` is only read for the matches of a search."""
    if len(command) > MAX_COMMAND:
        return []
    try:
        pipelines = _Parser(command).parse()
    except _GiveUp:
        return []
    for pipeline in pipelines:
        for stage in pipeline.stages:
            while re.match(r"\w+=", stage.name, re.ASCII):
                stage.words.pop(0)
            if stage.name in _KEYWORDS:
                return []
    folder = _Folder()
    # Whether nothing but the pipeline at an index can have printed anything.
    loud = [
        index
        for index, pipeline in enumerate(pipelines)
        if any(stage.name not in _QUIET for stage in pipeline.stages)
    ]
    found: list[Access] = []
    for index, (pipeline, sure) in enumerate(zip(pipelines, _certain(pipelines), strict=True)):
        if sure is None:
            continue
        first = pipeline.stages[0]
        if first.name in ("cd", "pushd", "popd"):
            folder.change(pipeline, sure=sure)
        elif not sure or first.unsure:
            continue
        elif first.name == "rm":
            args = _options(first.words[1:], _RM)
            paths = folder.placed(args.operands if args is not None else [])
            found += [Access(path, "delete", None, None) for path in paths]
        elif first.name in _SEARCHERS:
            is_alone = all(other == index for other in loud[:2])
            found += _searched(pipeline, folder, stdout if is_alone else None)
        else:
            found += _read(pipeline, folder)
    return found


_RM = re.compile(r"-[rRfvd]+|--(recursive|force|verbose)")


def _searched(pipeline: _Pipeline, folder: _Folder, stdout: str | None) -> list[Access]:
    first, *rest = pipeline.stages
    search = _search(first.words[1:])
    if search is None:
        return []
    matches: list[Access] = []
    keeps_lines = all(stage.name in _KEEPS_LINES and not stage.redirected for stage in rest)
    if stdout is not None and keeps_lines and not first.redirected:
        only_file = search.operands[0].text if len(search.operands) == 1 else None
        for match in printed_matches(
            stdout,
            only_file,
            lists_files=search.lists_files,
            has_numbers=search.has_numbers,
        ):
            path = folder.place(match.path)
            if path is not None:
                matches.append(Access(path, "search", match.first, match.last))
    matched = {match.path for match in matches}
    named = [path for path in folder.placed(search.operands) if path not in matched]
    return [Access(path, "search", None, None) for path in named] + matches


def _read(pipeline: _Pipeline, folder: _Folder) -> list[Access]:
    first, *rest = pipeline.stages
    read = None if first.redirected else _reader(first.name, first.words[1:])
    if read is None:
        return []
    spans = read.spans
    is_search = False
    for stage in rest:
        if stage.unsure or stage.redirected or len(read.operands) != 1:
            return []
        if stage.name in _SEARCHERS:
            search = _search(stage.words[1:])
            if search is not None and not search.operands:
                is_search = True
                continue
        through = _reader(stage.name, stage.words[1:])
        if through is None or through.operands:
            return []
        if not is_search:
            pairs = [_within(outer, inner) for outer in spans for inner in through.spans]
            spans = [span for span in pairs if span is not None]
        if len(spans) > 1 and stage.name not in ("cat", "nl", "cut"):
            return []
    paths = folder.placed(read.operands)
    if is_search:
        return [Access(path, "search", None, None) for path in paths]
    return [Access(path, "read", *span) for path in paths for span in spans]
