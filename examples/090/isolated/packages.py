"""Prefetch Debian packages concurrently. APT verifies signed metadata and packages."""

import concurrent.futures
import hashlib
import shlex
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import unquote

install = [
    "apt-get",
    "install",
    "-y",
    "--no-install-recommends",
    "python3-qgis",
    "python3-gdal",
    "python3-numpy",
    "python3-scipy",
    "python3-pil",
    "qgis-providers",
    "fonts-dejavu-core",
    "fonts-noto-cjk",
]


def checksums():
    result = {}
    proc = subprocess.Popen(
        ["apt-cache", "dumpavail"], stdout=subprocess.PIPE, text=True
    )
    filename = None
    for line in proc.stdout:
        if line.startswith("Filename: "):
            filename = Path(line.split()[1]).name
        if filename and line.startswith("SHA256: "):
            result[filename] = line.split()[1]
            filename = None
    if proc.wait():
        raise RuntimeError("Cannot read signed APT index")
    return result


def fetch(line):
    url, name, length = shlex.split(line)[:3]
    expected = hashes[unquote(url.split("/")[-1])]
    target = Path("/var/cache/apt/archives") / name
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        return
    for trial in range(4):
        try:
            address = (
                url.replace("%2b", "+").replace("%2B", "+") if trial % 2 == 0 else url
            )
            with urllib.request.urlopen(address, timeout=100) as stream:
                raw = stream.read()
            actual = hashlib.sha256(raw).hexdigest()
            if len(raw) != int(length) or actual != expected:
                raise ValueError("APT metadata mismatch")
            target.write_bytes(raw)
            return
        except (OSError, ValueError) as exc:
            print(name, exc)
            time.sleep(1 + trial)


hashes = checksums()
lines = subprocess.check_output([*install, "--print-uris"], text=True).splitlines()
with concurrent.futures.ThreadPoolExecutor(12) as pool:
    list(pool.map(fetch, (line for line in lines if line.startswith("'https://"))))
subprocess.run(install, check=True)
