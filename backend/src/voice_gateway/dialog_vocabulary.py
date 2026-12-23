"""Small pronunciation vocabulary from public primary itineraries in the wiki."""
import os
import re
import stat
from contextlib import ExitStack
from itertools import islice

from .dialog_search import _routes
from .knowledge.live_review import _private


def place_names(vault):
    """Expose just place labels, never full pages or free-form instructions."""
    names = {}
    remaining = 1_000_000
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    try:
        with ExitStack() as stack:
            folder = None
            for part in (vault, "Затея", "wiki", "concepts"):
                folder = os.open(part, flags, dir_fd=folder)
                stack.callback(os.close, folder)
            with os.scandir(folder) as entries:
                files = sorted(e.name for e in islice(entries, 512)
                               if not e.name.startswith(".") and e.name.endswith(".md"))
            for name in files:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_size > min(remaining, 65536):
                            continue
                        raw = stream.read(info.st_size)
                        remaining -= len(raw)
                        text = raw.decode("utf-8")
                except (OSError, UnicodeError):
                    continue
                if _private(text) or re.search(r"(?im)^status: *['\"]?(draft|archived|superseded)\b", text):
                    continue
                for _, _, stops, primary in _routes([dict(path=name, content=text)]):
                    if primary:
                        for stop in stops:
                            if re.fullmatch(r"[А-ЯЁA-Z][а-яёА-ЯЁa-zA-Z-]{1,30}(?: [А-ЯЁA-Z][а-яёА-ЯЁa-zA-Z-]{1,30}){0,2}", stop):
                                names[stop] = None
                                if len(names) >= 24:
                                    return list(names)
    except OSError:
        return []
    return list(names)
