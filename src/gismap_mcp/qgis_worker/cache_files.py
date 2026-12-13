"""Serialize cooperating processes and publish verified files with rollback."""

import hashlib
import os
from contextlib import contextmanager
from uuid import uuid4


@contextmanager
def locked(root):
    with (root / ".workflow.lock").open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX)
        yield  # Closing the descriptor releases the lock.


def sibling(path):
    return path.with_name(f".{uuid4().hex}.tmp")


class PendingFiles:
    def __init__(self):
        self.pending = {}

    def copy(self, source, target):
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError("Unsafe destination")
        if target in self.pending:
            raise ValueError("Duplicate destination")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = sibling(target)
        self.pending[target] = temp
        digest = hashlib.sha256()
        before = source.stat()
        with source.open("rb") as reader, temp.open("xb") as writer:
            for chunk in iter(lambda: reader.read(1024**2), b""):
                digest.update(chunk)
                writer.write(chunk)
        after = source.stat()
        if (
            before.st_size != temp.stat().st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != after.st_size
            or before.st_ino != after.st_ino
        ):
            raise OSError("Source changed during copy")
        os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
        return digest.hexdigest()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        for temp in self.pending.values():
            temp.unlink(missing_ok=True)

    def publish(self, commit):
        backups = {}
        try:
            for target, temp in self.pending.items():
                backup = None
                if target.exists():
                    backup = sibling(target)
                    target.replace(backup)
                backups[target] = backup
                temp.replace(target)
            commit()
        except BaseException:
            for target, backup in reversed(backups.items()):
                if backup:
                    backup.replace(target)
                else:
                    target.unlink(missing_ok=True)
            raise
        for backup in backups.values():
            if backup:
                backup.unlink()
