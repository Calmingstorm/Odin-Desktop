"""Private temporary files for the isolated audio worker (Odin's ``src/audio``).

Each worker launch needs its input as an independent, read-only open of the file: a
duplicate descriptor would share the file position and keep write access. Linux reopens
the anonymous file through ``/proc/self/fd`` and Windows through ``ReOpenFile``, so both
use the standard anonymous temporary file. macOS has neither, so its files are created
with a second, read-only open made before the name is removed.
"""
from __future__ import annotations

import tempfile

from .variants import darwin_variant


@darwin_variant("src.desktop.platform.macos_audio:private_temporary_file")
def TemporaryFile():  # noqa: N802 - the name src/audio already calls
    return tempfile.TemporaryFile()
