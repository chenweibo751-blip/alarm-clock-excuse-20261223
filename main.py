#!/usr/bin/env python3
"""Write one line in the alarm clock's own voice excusing why it never rang.

The entry is a single sentence of at most 160 characters.  It is validated
before anything touches disk, written atomically (temp file in the target
directory, fsync, then ``os.replace``), and read back afterwards so a
truncated or corrupted ``entry.txt`` can never pass silently.
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Mapping, Optional, Sequence

LINE = (
    "In my defense, I hit snooze on myself at 6:30, dreamed I was a "
    "cathedral bell, and woke at 9:04 to find us both unemployed."
)
LIMIT = 160
ENTRY_NAME = "entry.txt"
OUTPUT_ENV_VAR = "MAKEFUN_OUTPUT_DIR"
FILE_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH  # 0644


class EntryError(ValueError):
    """The excuse line does not satisfy the one-line entry rules."""


def validate_line(line: object, limit: int = LIMIT) -> str:
    """Return ``line`` unchanged, or raise :class:`EntryError` explaining why.

    Rules: a string of 1..``limit`` characters, exactly one line, no
    leading/trailing or repeated whitespace, no control/format characters,
    and a terminal punctuation mark so it reads as a complete excuse.
    """
    if not isinstance(line, str):
        raise EntryError(f"entry must be text, got {type(line).__name__}")
    if not line:
        raise EntryError("entry must not be empty")
    if line != line.strip():
        raise EntryError("entry must not have leading or trailing whitespace")
    if "\n" in line or "\r" in line:
        raise EntryError("entry must be one line")
    if len(line) > limit:
        raise EntryError(f"entry must be 1-{limit} chars, got {len(line)}")
    if "  " in line or "\t" in line:
        raise EntryError("entry must use single spaces between words")
    for char in line:
        category = unicodedata.category(char)
        if category.startswith("C"):
            raise EntryError(f"entry contains a control character: {char!r}")
    if line[-1] not in ".!?":
        raise EntryError("entry must end with terminal punctuation (. ! ?)")
    # Reject anything that cannot round-trip as clean UTF-8 text.
    try:
        line.encode("utf-8").decode("utf-8")
    except UnicodeError as exc:  # pragma: no cover - defensive
        raise EntryError(f"entry is not valid UTF-8 text: {exc}") from exc
    if "\ufffd" in line:
        raise EntryError("entry contains a replacement character")
    return line


def resolve_output_dir(
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[Path] = None,
) -> Path:
    """Pick the output directory, preserving the original precedence.

    1. ``$MAKEFUN_OUTPUT_DIR`` when set to a non-blank path (``~`` expanded).
    2. ``/output`` when it exists and is writable (the make.fun runner).
    3. ``./output`` under the current working directory.
    """
    environ = os.environ if env is None else env
    configured = environ.get(OUTPUT_ENV_VAR)
    if configured is not None:
        if not configured.strip():
            raise EntryError(f"{OUTPUT_ENV_VAR} is set but blank")
        return Path(configured.strip()).expanduser()
    runner_dir = Path("/output")
    if runner_dir.is_dir() and os.access(runner_dir, os.W_OK):
        return runner_dir
    return (cwd or Path.cwd()) / "output"


def _fsync_dir(directory: Path) -> None:
    """Best-effort fsync of a directory so the rename itself is durable."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically with mode 0644.

    The bytes land in a temporary file in the same directory (same
    filesystem, so the rename is atomic), are flushed and fsynced, get
    their final permissions, and only then replace any previous entry.
    A crash mid-write therefore leaves either the old file or the new
    one, never a half-written entry; the temp file is removed on error.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, FILE_MODE)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def write_entry(directory: Path, line: str = LINE) -> Path:
    """Validate ``line``, write it to ``directory/entry.txt``, verify it.

    Verification is byte-exact and structural: the file must decode as
    UTF-8, hold exactly the validated line plus one trailing newline,
    and carry mode 0644.  A pre-existing non-directory at ``directory``
    (or a directory where the entry file belongs) is reported as a
    clear error instead of surfacing as a bare ``IsADirectoryError``
    from deep inside the write.
    """
    validated = validate_line(line)
    payload = f"{validated}\n".encode("utf-8")
    if directory.exists() and not directory.is_dir():
        raise EntryError(f"output path is not a directory: {directory}")
    path = directory / ENTRY_NAME
    if path.is_dir() and not path.is_symlink():
        raise EntryError(f"entry path is a directory: {path}")
    atomic_write(path, payload)
    written = path.read_bytes()
    if written != payload:
        raise OSError(
            f"read-back mismatch for {path}: wrote {len(payload)} bytes, "
            f"read {len(written)} bytes"
        )
    text = written.decode("utf-8")
    if text.count("\n") != 1 or not text.endswith("\n"):
        raise OSError(f"entry file is not exactly one line: {path}")
    if validate_line(text[:-1]) != validated:
        raise OSError(f"entry file content changed on disk: {path}")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != FILE_MODE:
        raise OSError(f"entry file mode is {mode:04o}, expected {FILE_MODE:04o}")
    return path


__all__ = [
    "ENTRY_NAME",
    "FILE_MODE",
    "LIMIT",
    "LINE",
    "OUTPUT_ENV_VAR",
    "EntryError",
    "atomic_write",
    "main",
    "resolve_output_dir",
    "validate_line",
    "write_entry",
]


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print(f"usage: {Path(sys.argv[0]).name}  (no arguments)", file=sys.stderr)
        return 2
    try:
        line = validate_line(LINE)
        write_entry(resolve_output_dir(), line)
    except (EntryError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{len(line)} chars")
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
