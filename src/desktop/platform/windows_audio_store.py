"""Windows storage for Odin's audio clip store (``src/audio/store.py``).

Odin checks the store's folder and database with POSIX ownership, mode bits and
``O_NOFOLLOW``. This is the same transaction on Desktop's Windows private-storage
contract: the folder chain is held from the volume root to the store's own folder (a
private endpoint, repaired when the user owns it), the database and its journal are
verified as owner-only regular files with one link and no reparse point, and SQLite
opens the database through the held chain.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing

from ...audio.store import _UNAVAILABLE
from . import win32
from .windows_files import OWN_NAMESPACE, held, open_file

_DATABASE = "clips.sqlite3"


def prepare_sound_index(directory, name: str) -> None:
    """Create or check the Sound library index without following a reparse point."""
    with held(directory, namespace=OWN_NAMESPACE, private_leaf=True) as chain:
        win32.close(open_file(chain, name, write=True, create=True))


def transaction(self, *, write: bool = True, initialize: bool = False
                ) -> Iterator[sqlite3.Connection]:
    try:
        with held(self.directory, create=True, namespace=OWN_NAMESPACE,
                  private_leaf=True) as chain:
            # SQLite's own sidecars stay under the same rule as the database.
            for name in (_DATABASE + "-journal", _DATABASE + "-wal", _DATABASE + "-shm"):
                try:
                    win32.close(open_file(chain, name))
                except FileNotFoundError:
                    continue
            win32.close(open_file(chain, _DATABASE, write=True, create=True))
            with closing(sqlite3.connect(str(chain.child(_DATABASE)), timeout=5)) as db, db:
                db.execute("PRAGMA synchronous=EXTRA")
                db.execute("PRAGMA secure_delete=ON")
                if initialize:
                    db.execute("PRAGMA auto_vacuum=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
    except (OSError, sqlite3.Error):
        raise ValueError(_UNAVAILABLE) from None
