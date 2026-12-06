"""Small JSON state files (stats/...): read with a default, written atomically."""
import json
import os

from modules import atomic_file


def load(path: str | os.PathLike, default):
    """The file's data; `default` if there is no file."""
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fileobj:
        return json.load(fileobj)


def load_or(path: str | os.PathLike, default):
    """The file's data; `default` if there is no file or it can't be read (edited by hand, half-written)."""
    try:
        return load(path, default)
    except (OSError, ValueError):
        return default


def stamp(path: str) -> tuple[int, int, int] | None:
    """(mtime, size, inode) of the file, None if there is none: what a cache of what was read from it is checked by.
    The inode: save's rename gives each rewrite a new one, even within one mtime tick and at the same size."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def save(path: str, data):
    """Written whole or not at all (modules/atomic_file.py)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # dumps, not dump: only the one-shot call uses the C encoder (~4x faster), and a big
    # ledger (stats/pm_mailing.json) is rewritten on the event loop
    atomic_file.write(path, json.dumps(data, ensure_ascii=False))


def append_line(path: str, entry: dict):
    """`entry` as a line of the append-only log (.jsonl) at `path`."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fileobj:
        fileobj.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_lines(path: str) -> list[dict]:
    """The log's entries (append_line's), in order; none without the file; a line cut by a crash mid-write is
    skipped."""
    if not os.path.exists(path):
        return []
    entries = []
    with open(path, encoding="utf-8") as fileobj:
        for line in fileobj:
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    return entries
