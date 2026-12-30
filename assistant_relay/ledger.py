"""Private, bounded turn metadata. Only live sessions open the local store."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat


MAX_EVENTS = 10_000
_ROW_BYTES = 512
_STORE = ".route-assistant-relay"
_HISTORY = "usage.jsonl"
_MARKER = ".active"
_IGNORE = b"*\n"
_FIELDS = ("session", "time", "mode", "rounds", "turn", "provider", "outcome",
           "attempted", "chars", "input_tokens", "output_tokens")
_OUTCOMES = ("completed", "limit", "rate_limit", "billing", "auth", "unavailable",
             "truncated", "refused", "rejected", "uncertain", "withheld", "cancelled",
             "context_limit", "usage_cap", "storage", "blocked")
_CHECK_USAGE = ("limit", "rate_limit", "billing", "uncertain", "storage")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK


class StorageError(ValueError):
    """The store is unsafe, unavailable or cannot fit the next session."""


class Cancelled(Exception):
    """The user declined to start after a previous stop."""


def _require(condition):
    if not condition:
        raise StorageError("Check the local usage store and available space.")


def _integer(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def validate_event(event):
    """Project a single event onto the exact fields accepted by storage and reports."""
    if type(event) is not dict or event.keys() != set(_FIELDS):
        raise ValueError("Invalid usage fields.")
    row = {key: event[key] for key in _FIELDS}
    if (type(row["session"]) is not str or not re.fullmatch(r"[a-f0-9]{16}", row["session"])
            or not _integer(row["time"], 253402300799)
            or type(row["mode"]) is not str or row["mode"] not in ("live", "manual", "demo")
            or not _integer(row["rounds"], 3) or not row["rounds"]
            or not _integer(row["turn"], 2 * row["rounds"]) or not row["turn"]
            or type(row["provider"]) is not str
            or row["provider"] != ("chatgpt" if row["turn"] % 2 else "claude")
            or type(row["outcome"]) is not str or row["outcome"] not in _OUTCOMES
            or type(row["attempted"]) is not bool or not _integer(row["chars"], 48_000)):
        raise ValueError("Invalid usage values.")
    if row["attempted"]:
        if row["mode"] != "live" or not row["chars"]:
            raise ValueError("Invalid attempt.")
    elif (row["mode"] == "live" and row["outcome"] == "completed"
          or row["input_tokens"] is not None or row["output_tokens"] is not None):
        raise ValueError("Invalid local turn.")
    for key in ("input_tokens", "output_tokens"):
        if row[key] is not None and not _integer(row[key], 1_000_000_000):
            raise ValueError("Invalid token count.")
    return row


@contextmanager
def _store(create):
    home = Path.home()
    _require(home.is_absolute() and ".." not in home.parts)
    with ExitStack() as stack:
        root = os.open(home, _DIR_FLAGS)
        stack.callback(os.close, root)
        owner = os.fstat(root)
        _require(owner.st_uid == os.getuid() and not owner.st_mode & 0o022)
        if create:
            try:
                os.mkdir(_STORE, mode=0o700, dir_fd=root)
                os.fsync(root)
            except FileExistsError:
                pass
        try:
            directory = os.open(_STORE, _DIR_FLAGS, dir_fd=root)
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        stack.callback(os.close, directory)
        info = os.fstat(directory)
        _require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700)
        # Lock the directory itself so there is no lock file to replace or remove.
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory


def _check_file(fd, maximum):
    info = os.fstat(fd)
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= maximum)
    return info.st_size


def _read(directory, name, maximum):
    try:
        fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        length = _check_file(fd, maximum)
        data = stream.read(maximum + 1)
        _require(len(data) == length)
        return data


def _new_file(directory, name, data):
    flags = os.O_WRONLY | os.O_EXCL | os.O_CREAT | _FILE_FLAGS
    fd = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        _check_file(fd, 0)
        _require(os.write(fd, data) == len(data))
        os.fsync(fd)
    finally:
        os.close(fd)


def _next(rows, sessions, event):
    row = validate_event(event)
    _require(row["mode"] == "live" and len(rows) < MAX_EVENTS)
    if row["turn"] == 1:
        _require(row["session"] not in sessions)
        sessions.add(row["session"])
    else:
        _require(bool(rows))
        last = rows[-1]
        _require(last["session"] == row["session"] and last["rounds"] == row["rounds"]
                 and last["outcome"] == "completed" and row["turn"] == last["turn"] + 1)
    return row


def _load(directory):
    def unique(pairs):
        obj = dict(pairs)
        _require(len(obj) == len(pairs))
        return obj

    rows = []
    sessions = set()
    if directory is None:
        return rows, sessions, False
    ignore = _read(directory, ".gitignore", len(_IGNORE))
    _require(ignore in (None, _IGNORE))
    marker = _read(directory, _MARKER, 16)
    _require(marker in (None, b"active\n"))
    data = _read(directory, _HISTORY, MAX_EVENTS * _ROW_BYTES) or b""
    if data:
        _require(data.endswith(b"\n") and data.count(b"\n") <= MAX_EVENTS)
        for line in data[:-1].split(b"\n"):
            _require(len(line) < _ROW_BYTES)
            rows.append(_next(rows, sessions, json.loads(line.decode("ascii"), object_pairs_hook=unique)))
    incomplete = bool(rows and rows[-1]["outcome"] == "completed"
                      and rows[-1]["turn"] < rows[-1]["rounds"] * 2)
    return rows, sessions, marker is not None or incomplete


def history():
    """Read without creating a store. Return metadata and an interruption warning."""
    with _store(False) as directory:
        rows, _, interrupted = _load(directory)
        return rows, interrupted


@contextmanager
def live(confirm):
    """Own the store until the session exits. Only confirmed starts can clear a prior warning."""
    with _store(True) as directory:
        rows, sessions, interrupted = _load(directory)
        _require(len(rows) + 6 <= MAX_EVENTS)
        last = rows[-1] if rows else None
        if (interrupted or (last and (last["outcome"] in _CHECK_USAGE
                                     or (last["attempted"] and last["outcome"] == "cancelled")))):
            if confirm() is not True:
                raise Cancelled()
        if _read(directory, ".gitignore", len(_IGNORE)) is None:
            _new_file(directory, ".gitignore", _IGNORE)
        if _read(directory, _MARKER, 16) is None:
            _new_file(directory, _MARKER, b"active\n")
        os.fsync(directory)
        initial = len(rows)
        failed = False
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _FILE_FLAGS
        fd = os.open(_HISTORY, flags, 0o600, dir_fd=directory)
        try:
            _check_file(fd, MAX_EVENTS * _ROW_BYTES)
            os.fsync(directory)

            def record(event):
                nonlocal failed
                _require(not failed)
                failed = True
                row = _next(rows, sessions, event)
                _require((row["turn"] == 1) == (len(rows) == initial))
                line = json.dumps(row, separators=(",", ":")).encode("ascii") + b"\n"
                _require(len(line) <= _ROW_BYTES)
                offset = _check_file(fd, MAX_EVENTS * _ROW_BYTES)
                if os.write(fd, line) != len(line):
                    os.ftruncate(fd, offset)
                    raise StorageError("The usage row could not be saved.")
                os.fsync(fd)
                rows.append(row)
                failed = False

            yield record
            _require(not failed)
        finally:
            os.close(fd)
        if len(rows) > initial and rows[-1]["outcome"] == "completed":
            _require(rows[-1]["turn"] == 2 * rows[-1]["rounds"])
        os.unlink(_MARKER, dir_fd=directory)
        os.fsync(directory)
