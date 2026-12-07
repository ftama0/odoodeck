"""Odoo's log format into entries (spec: Runner). Tracebacks fold into the entry that announced them."""

import re
from dataclasses import dataclass, field

HEAD = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) (?P<pid>\d+) "
    r"(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL|TEST) (?P<db>\S+) (?P<logger>[\w.\-]+): (?P<message>.*)$"
)
FRAME = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+)')
# A line that continues the previous entry rather than starting one (a bare print() starts one).
CONTINUATION = re.compile(
    r"^(\s|Traceback \(most recent call last\)|[\w.]+(Error|Exception|Warning)\b|During handling)"
)
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
UNCAUGHT = ("Traceback (most recent call last)", "Exception in thread")


@dataclass
class LogEntry:
    seq: int
    level: str
    message: str
    time: str | None = None
    pid: int | None = None
    db: str | None = None
    logger: str | None = None
    file: str | None = None
    line: int | None = None
    lines: list[str] = field(default_factory=list, repr=False)

    def add(self, text: str) -> None:
        self.lines.append(text)
        self.message += "\n" + text
        frame = FRAME.search(text)
        if frame:  # the deepest frame wins: that is where the error was raised
            self.file, self.line = frame["file"], int(frame["line"])

    def at_least(self, level: str) -> bool:
        wanted = LEVELS.index(level.upper()) if level.upper() in LEVELS else 0
        return (LEVELS.index(self.level) if self.level in LEVELS else 1) >= wanted


class LogParser:
    def __init__(self) -> None:
        self._seq = 0
        self.last: LogEntry | None = None

    def feed(self, raw: str) -> tuple[LogEntry, bool]:
        """The entry this line belongs to, and whether it is new (False: an earlier entry grew)."""
        text = raw.rstrip("\r\n")
        if not text.strip() and self.last is not None:  # blank lines carry nothing worth a row
            return self.last, False
        head = HEAD.match(text)
        if head is None and self.last is not None and CONTINUATION.match(text):
            self.last.add(text)
            return self.last, False
        self._seq += 1
        if head is None:
            # An uncaught exception printed to stderr (a thread's, or one raised before logging is set up).
            level = "ERROR" if text.startswith(UNCAUGHT) else "INFO"
            entry = LogEntry(seq=self._seq, level=level, message=text)
        else:
            entry = LogEntry(
                seq=self._seq,
                level=head["level"],
                message=head["message"],
                time=head["time"],
                pid=int(head["pid"]),
                db=None if head["db"] == "?" else head["db"],
                logger=head["logger"],
            )
        self.last = entry
        return entry, True
