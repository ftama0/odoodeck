"""Child processes. Every child gets stdin=DEVNULL: the core's own stdin is the pipe the app watches."""

import re
import subprocess
from collections.abc import Callable, Mapping

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_lines(
    args: list[str], on_line: Callable[[str], None], env: Mapping[str, str] | None = None, cwd: str | None = None
) -> int:
    """Run a command to the end, passing each output line (split on CR too, for progress bars)."""
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=dict(env) if env is not None else None,
        cwd=cwd,
        creationflags=NO_WINDOW,
    )
    assert proc.stdout is not None
    buf = b""
    while chunk := proc.stdout.read1(4096):  # type: ignore[attr-defined]
        buf += chunk
        *lines, buf = re.split(rb"[\r\n]", buf)
        for line in lines:
            on_line(line.decode("utf-8", "replace"))
    if buf:
        on_line(buf.decode("utf-8", "replace"))
    return proc.wait() & 0xFFFFFFFF


Runner = Callable[..., int]
