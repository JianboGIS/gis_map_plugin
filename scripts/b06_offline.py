"""Seal the two local wheelhouses and probe an isolated uvx installation."""

import argparse
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile

if __package__:
    from . import phase125_install as install
else:
    import phase125_install as install

require = install.require
CURRENT = "0.9.0"
PREVIOUS = "0.8.2"
UV = "0.12.19"


def inventory(folder):
    hashes = {}
    names = set()
    for path in sorted(folder.iterdir()):
        require(path.is_file() and not path.is_symlink(), path)
        fields = path.name.split("-")
        require(path.suffix == ".whl" and len(fields) in (5, 6), path.name)
        name = fields[0].lower().replace("_", "-")
        require(name not in names and name != "gismap-mcp", path.name)
        if name == "uv":
            require(fields[1] == UV, path.name)
        names.add(name)
        hashes[path.name] = install.digest(path)
    require({"uv", "mcp", "numpy", "pillow", "pypdf"} <= names, folder)
    return hashes


def verify(bundle, seal=False):
    current, version, old = install.release_pair(
        bundle / "dist", bundle / "previous", CURRENT
    )
    require(version == PREVIOUS, version)
    lock = {
        "dist": current,
        "previous": old,
        "wheels": inventory(bundle / "wheels"),
        "linux-wheels": inventory(bundle / "linux-wheels"),
    }
    path = bundle / "offline-lock.json"
    if seal:
        with path.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(lock, stream, indent=2, sort_keys=True)
            stream.write("\n")
    require(json.loads(path.read_bytes()) == lock, "Offline file set or SHA mismatch")
    return install.digest(path)


def network():
    interfaces = [name for _, name in socket.if_nameindex()]
    require(interfaces == ["lo"], interfaces)
    for family, addr in [
        (socket.AF_INET, "192.0.2.1"),
        (socket.AF_INET6, "2001:db8::1"),
    ]:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((addr, 80))
        except OSError as exc:
            if exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAFNOSUPPORT):
                continue
            raise
        raise ValueError(f"External route to {addr}")
    return {"interfaces": interfaces, "external_routes": False}


def sample(path):
    """Three synthetic projected points, independent of private G06 inputs."""
    data = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:4526"}},
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [38500000 + i * 2000, 3100000],
                },
                "properties": {"id": i},
            }
            for i in range(3)
        ],
    }
    path.write_bytes(json.dumps(data, indent=2).encode("utf8"))


def check_extents(path):
    """Check the projected extent of each 500 m point buffer, in metres."""
    with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        rows = db.execute(
            "SELECT minx,maxx,miny,maxy FROM rtree_uvx_geom ORDER BY minx"
        ).fetchall()
    expected = [
        (x - 500, x + 500, 3099500, 3100500) for x in (38500000, 38502000, 38504000)
    ]
    require(rows == expected, rows)
    return rows


def check_polygons(path):
    """Validate this fixture's 2D GPKG output and hash the inner ISO WKB."""
    with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        rows = db.execute("SELECT geom FROM uvx ORDER BY fid").fetchall()
    require(len(rows) == 3, len(rows))
    polygons = []
    errors = []
    for index, (blob,) in enumerate(rows):
        # Little-endian GPKG, 2D envelope, EPSG:4526.
        require(blob[:8] == struct.pack("<2sBBi", b"GP", 0, 3, 4526), "GPKG header")
        wkb = blob[40:]
        if wkb.startswith(struct.pack("<BII", 1, 6, 1)):
            wkb = wkb[9:]  # unwrap only a single-member MultiPolygon
        require(wkb.startswith(struct.pack("<BIII", 1, 3, 1, 21)), "Buffer ring")
        points = list(struct.iter_unpack("<dd", wkb[13:]))
        require(len(points) == 21 and points[0] == points[-1], "Unclosed ring")
        center = (38500000 + index * 2000, 3100000)
        for point in points:
            delta = abs(math.dist(point, center) - 500)
            require(delta < 1e-6, delta)
            errors.append(delta)
        polygons.append(hashlib.sha256(wkb).hexdigest())
    return {"polygon_sha256": polygons, "max_radius_error_m": max(errors)}


def prepare_uvx(cwd, env, wheels, wheel, out):
    python = sys._base_executable
    tool = cwd / "tool"
    windows = sys.platform == "win32"
    bin_dir = tool / ("Scripts" if windows else "bin")
    exe = bin_dir / ("uvx.exe" if windows else "uvx")
    with (out / "bootstrap.log").open("wb") as log:

        def run(*args):
            subprocess.run(
                args,
                env=env,
                cwd=cwd,
                check=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=120,
            )

        run(python, "-I", "-m", "venv", tool)
        run(
            bin_dir / ("python.exe" if windows else "python"),
            "-I",
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--find-links",
            wheels,
            "uv==" + UV,
        )
        run(exe, "--version")
    return [
        exe,
        "--no-config",
        "--offline",
        "--isolated",
        "--no-index",
        "--no-python-downloads",
        "--cache-dir",
        cwd / "empty-cache",
        "--find-links",
        wheels,
        "--python",
        python,
        "--from",
        wheel,
        "gismap-mcp",
    ]


def run_probe(bundle, out, qgis, missing):
    windows = sys.platform == "win32"
    require(windows or sys.platform == "linux", sys.platform)
    require(sys.version_info[:2] == (3, 12), sys.version)
    isolation = {"verified": False} if windows else network()
    lock = verify(bundle)
    out.mkdir(parents=True, exist_ok=False)
    wheels = bundle / ("wheels" if windows else "linux-wheels")
    wheel = bundle / "dist" / f"gismap_mcp-{CURRENT}-py3-none-any.whl"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("UV_", "PIP_", "PYTHON", "GISMAP_", "VIRTUAL_ENV"))
    }
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        PIP_NO_INDEX="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        GISMAP_BACKEND="headless",
        UV_OFFLINE="1",
    )
    version = None
    if not missing:
        version = 34415 if windows else 34006
        env["GISMAP_QGIS_ROOT"] = str(qgis.resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="离线 复验 ") as temp:
        cwd = Path(temp).resolve()
        source = cwd / "输入.geojson"
        sample(source)
        before = install.digest(source)
        argv = prepare_uvx(cwd, env, wheels, wheel, out)
        require(not (cwd / "empty-cache").exists(), "Cache already exists")
        result = install.probe(argv, cwd, env, out, "uvx", source, qgis_version=version)
        if not missing:
            result["extents_m"] = check_extents(out / "uvx.gpkg")
            result.update(check_polygons(out / "uvx.gpkg"))
        require(install.digest(source) == before and verify(bundle) == lock, "Changed")
        shutil.copyfile(source, out / source.name)
    report = dict(
        candidate=CURRENT,
        wheel_sha256=install.digest(wheel),
        lock_sha256=lock,
        python=sys.version.split()[0],
        uv=UV,
        network=isolation,
        input_sha256=before,
        result=result,
    )
    install.save(out / "report.json", report)
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--out", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--seal", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--qgis", type=Path)
    mode.add_argument("--missing", action="store_true")
    args = parser.parse_args()
    root = args.bundle.resolve(strict=True)
    if args.seal or args.check:
        print(verify(root, args.seal))
    elif args.out:
        run_probe(root, args.out.resolve(), args.qgis, args.missing)
    else:
        parser.error("--out is required for a probe")
