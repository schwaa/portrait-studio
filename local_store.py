"""Atomic writes for local library metadata and media."""

import tempfile
from pathlib import Path


def write_atomic(target, data, *, staging_dir=None):
    with tempfile.NamedTemporaryFile(dir=staging_dir or target.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with output:
                output.write(data)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
