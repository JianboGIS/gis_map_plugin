"""Bounded, checksum-verified extraction of OSGeo's public ZIP members."""

import hashlib
import io
import json
import shutil
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
INDEX = "https://grass.osgeo.org/sampledata/north_carolina/"
LICENSE = "https://creativecommons.org/licenses/by-sa/3.0/"


class RemoteZip(io.RawIOBase):
    """Seek through a pinned ZIP over HTTP Range without downloading the entire file."""

    def __init__(self, source):
        self.size = source["archive_bytes"]
        self.etag = source["archive_etag"]
        self.url = source["archive_url"]
        self.position = 0
        self.received = 0

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = (0, self.position, self.size)[whence] + offset
        if self.position < 0:
            raise ValueError("Negative ZIP offset")
        return self.position

    def read(self, n=-1):
        start = self.position
        end = self.size if n < 0 else min(start + n, self.size)
        length = end - start
        if length <= 0:
            return b""
        if self.received + length > 12 * 1024 * 1024:
            raise ValueError("ZIP range download exceeds the per-archive 12 MiB limit")
        # Cache keys distinguish byte ranges for proxies which cache by URL.
        request = Request(
            f"{self.url}?range={start}-{end - 1}",
            headers={
                "Range": f"bytes={start}-{end - 1}",
                "Accept-Encoding": "identity",
            },
        )
        with urlopen(request, timeout=45) as response:
            expected_range = f"bytes {start}-{end - 1}/{self.size}"
            if (
                response.status != 206
                or response.headers.get("ETag") != self.etag
                or response.headers.get("Content-Range") != expected_range
            ):
                raise ValueError(
                    f"Unexpected response to {self.url} range {expected_range}"
                )
            data = response.read(length + 1)
        if len(data) != length:
            raise ValueError(f"Incomplete range from {self.url}")
        self.position = end
        self.received += length
        return data


def manifest():
    return json.loads((HERE / "sources.json").read_text(encoding="utf-8"))


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def snapshot(root):
    return {
        p.relative_to(root).as_posix(): digest(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def verify(root):
    expected = {entry["file"]: entry["sha256"] for entry in manifest()["files"]}
    actual = snapshot(root)
    if actual != expected:
        changed = [
            name
            for name in sorted(actual.keys() | expected.keys())
            if actual.get(name) != expected.get(name)
        ]
        raise ValueError(f"Input manifest mismatch: {', '.join(changed)}")
    return actual


def download(root):
    root.mkdir(parents=True, exist_ok=False)
    source = manifest()
    with RemoteZip(source) as remote, ZipFile(remote) as package:
        for entry in source["files"]:
            member = package.getinfo(entry["member"])
            if member.file_size != entry["bytes"]:
                raise ValueError(f"Source size changed for {member.filename}")
            with (
                package.open(member) as content,
                (root / entry["file"]).open("xb") as dest,
            ):
                shutil.copyfileobj(content, dest)
    verify(root)
    return remote.received
