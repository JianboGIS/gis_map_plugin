"""Offline Windows installation acceptance for a candidate and its predecessor."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import phase12_release as rpc
else:
    import phase12_release as rpc


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def checksums(folder, count=4):
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    hashes = {}
    for line in lines:
        expected, name = line.split(None, 1)
        require(Path(name).name == name and name not in hashes, name)
        hashes[name] = digest(folder / name)
        require(hashes[name] == expected, name)
    require(len(hashes) == count, hashes)
    return hashes


def release_pair(candidate, baseline, current):
    def version(text):
        require(isinstance(text, str) and re.fullmatch(r"\d+\.\d+\.\d+", text), text)
        return tuple(map(int, text.split(".")))

    def check(folder, expected=None):
        info = json.loads((folder / "manifest.json").read_bytes())
        versions = info["versions"]
        tag = versions["gismap_mcp"]
        version(tag)
        require(versions["client_plugin"] == tag and expected in (None, tag), tag)
        hashes = checksums(folder, 4 if tag == "0.7.0" else 3)
        required = {
            f"gismap_mcp-{tag}-py3-none-any.whl",
            f"gismap-mcp-{tag}.tar.gz",
            f"gismap-client-plugin-{tag}.zip",
        }
        require(required <= hashes.keys(), hashes)
        require(
            {a["file"]: a["sha256"] for a in info["artifacts"].values()} == hashes,
            folder,
        )
        return tag, hashes

    _, hashes = check(candidate, current)
    previous, old = check(baseline)
    require(version(previous) < version(current), previous)
    return hashes, previous, old


def inspect(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        table, geom, kind, crs = db.execute(
            "SELECT table_name,column_name,geometry_type_name,srs_id FROM "
            "gpkg_geometry_columns"
        ).fetchone()
        require(table.isidentifier() and geom.isidentifier(), table)
        count = db.execute(
            f"""SELECT count(*) FROM "{table}" WHERE substr("{geom}",1,2)=x'4750' """
        ).fetchone()[0]
        require(db.execute("pragma integrity_check").fetchone() == ("ok",), path)
        require(
            count == 3 and crs == 4526 and kind.endswith("POLYGON"), (count, crs, kind)
        )
        blobs = sorted(row[0] for row in db.execute(f'SELECT "{geom}" FROM "{table}"'))
        require(len(blobs) == count, table)
    return {
        "geometry_sha256": hashlib.sha256(b"".join(blobs)).hexdigest(),
        "count": count,
        "crs": crs,
        "geometry": kind,
        "sha256": digest(path),
    }


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def missing_qgis(info):
    error = info["error"]
    require(info["ok"] is False and error["code"] == "QGIS_ENVIRONMENT_ERROR", info)
    details = error["details"]
    require(details["code"] == "QGIS_NOT_FOUND", info)
    hints = details["hints"]
    require(isinstance(hints, list) and hints, info)
    require("GISMAP_QGIS_ROOT" in " ".join(hints), info)
    return {"code": details["code"], "hints": hints}


def probe(exe, cwd, env, out, label, source, *, qgis_version=34415):
    start = time.monotonic()
    target = cwd / (label + ".gpkg")
    with (
        (out / (label + ".stderr")).open("wb") as log,
        subprocess.Popen(
            exe if isinstance(exe, list) else [exe],
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
        ) as proc,
    ):
        reader = rpc._LineReader(proc.stdout)

        def call(n, method, params):
            result = rpc._send_rpc(proc, reader, n, method, params, 90)
            save(out / f"{label}-{n}.json", result)
            return result

        try:
            init = call(
                1,
                "initialize",
                {
                    "protocolVersion": rpc.MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "acceptance", "version": "1"},
                },
            )
            require(init["result"]["protocolVersion"] == rpc.MCP_PROTOCOL_VERSION, init)
            proc.stdin.write(
                b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            )
            proc.stdin.flush()
            tools = call(2, "tools/list", {})["result"]["tools"]
            require(
                len(tools) == 17 and {t["name"] for t in tools} == rpc.EXPECTED_TOOLS,
                label,
            )
            diag = call(
                3, "tools/call", {"name": "check_qgis_environment", "arguments": {}}
            )
            info = json.loads(rpc._tool_call_text(diag))
            if qgis_version is None:
                diagnosis = missing_qgis(info)
                proc.stdin.close()
                require(proc.wait(30) == 0 and not target.exists(), label)
                return dict(tools=len(tools), **diagnosis)
            require(info["ok"] and info["qgis_version_int"] == qgis_version, info)
            result = call(
                4,
                "tools/call",
                {
                    "name": "buffer_layer",
                    "arguments": {
                        "input_path": str(source),
                        "distance_m": 500,
                        "output_path": str(target),
                    },
                },
            )
            require(not result["result"].get("isError") and target.exists(), result)
            proc.stdin.close()
            require(proc.wait(30) == 0, label)
        finally:
            if proc.poll() is None:
                # A uvx launcher can own a live stdio child. Send EOF before
                # waiting so that the child releases the stdout reader too.
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
    artifact = shutil.copyfile(target, out / target.name)
    require(digest(artifact) == digest(target), label)
    return dict(
        seconds=round(time.monotonic() - start, 2),
        tools=len(tools),
        qgis=info["qgis_version"],
        **inspect(artifact),
    )


def preservation_files(cwd, project, env):
    config = cwd / "layout_presets.json"
    config.write_text('{"presets": {}}\n', encoding="utf8")
    env["GISMAP_PRESETS_DIR"] = str(cwd)
    protected = [config]
    if project:
        protected.append(shutil.copyfile(project, cwd / "已有 工程.qgz"))
    initial = {p.name: digest(p) for p in protected}
    return protected, initial


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--project", type=Path, help="QGZ to copy for preservation checks"
    )
    for key in ("release", "previous", "source", "wheels", "out", "qgis"):
        parser.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=True)
    return parser.parse_args()


def main():
    args = parse_args()
    repo = Path(__file__).resolve().parents[1]
    require(
        sys.platform == "win32" and not args.out.is_relative_to(args.source), args.out
    )
    args.out.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=args.out))
    print(out, flush=True)
    current = rpc._parse_pyproject(repo / "pyproject.toml")["version"]
    hashes, previous, old = release_pair(args.release, args.previous, current)
    source = args.source / "processed/vectors/czt_cities_proj.gpkg"
    report = {
        "release": hashes,
        "previous": old,
        "before": digest(source),
        "python": sys.version,
    }
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTHON", "GISMAP_", "PIP_", "VIRTUAL_ENV"))
    }
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        PIP_NO_INDEX="1",
        PIP_FIND_LINKS=args.wheels.as_uri(),
        PIP_NO_CACHE_DIR="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        GISMAP_BACKEND="headless",
        GISMAP_QGIS_ROOT=str(args.qgis),
    )
    env["PATH"] = os.pathsep.join(
        p
        for p in env["PATH"].split(os.pathsep)
        if not Path(p).resolve().is_relative_to(repo)
    )
    try:
        with tempfile.TemporaryDirectory(prefix="安装 验收 ") as temp:
            cwd = Path(temp).resolve()
            require(
                not cwd.is_relative_to(repo) and not cwd.is_relative_to(args.source),
                cwd,
            )
            report["cwd"] = str(cwd)
            protected, initial = preservation_files(cwd, args.project, env)
            report["protected"] = initial

            def copy_package(folder, name, expected):
                package = shutil.copyfile(folder / name, cwd / name)
                require(digest(package) == expected[name], name)
                return package

            wheel = copy_package(
                args.release, f"gismap_mcp-{current}-py3-none-any.whl", hashes
            )
            sdist = copy_package(args.release, f"gismap-mcp-{current}.tar.gz", hashes)
            saved = copy_package(
                args.previous, f"gismap_mcp-{previous}-py3-none-any.whl", old
            )
            geometry = set()
            for label, stages in [
                ("wheel", [("wheel", wheel, current)]),
                ("sdist", [("sdist", sdist, current)]),
                (
                    "transition",
                    [
                        ("baseline", saved, previous),
                        ("upgrade", wheel, current),
                        ("rollback", saved, previous),
                    ],
                ),
            ]:
                layer = shutil.copyfile(source, cwd / (label + " 输入.gpkg"))
                require(digest(layer) == report["before"], layer)
                venv = cwd / label
                python = venv / "Scripts/python.exe"
                exe = python.with_name("gismap-mcp.exe")

                def run(*cmd):
                    with (out / "install.log").open("ab") as log:
                        log.write((str(list(map(str, cmd))) + "\n").encode())
                        log.flush()
                        subprocess.run(
                            cmd,
                            check=True,
                            cwd=cwd,
                            env=env,
                            timeout=180,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                        )

                run(sys._base_executable, "-m", "venv", venv)
                for stage, package, version in stages:
                    run(
                        python,
                        "-m",
                        "pip",
                        "install",
                        "--no-compile",
                        "--upgrade",
                        package,
                    )
                    run(python, "-m", "pip", "check")
                    run(
                        python,
                        "-c",
                        """import gismap_mcp.server as s,sys,importlib.metadata as m
from pathlib import Path
print(s.__file__,sys.path)
assert Path(s.__file__).resolve().is_relative_to(Path(sys.prefix)/'Lib/site-packages')
assert not any(Path(p).resolve().is_relative_to(Path(sys.argv[1])) for p in sys.path)
import gismap_mcp
assert m.version('gismap-mcp')==gismap_mcp.__version__==sys.argv[2]
print(gismap_mcp.__version__,m.requires('gismap-mcp'))""",
                        repo,
                        version,
                    )
                    report[stage] = probe(exe, cwd, env, out, stage, layer)
                    require(digest(layer) == report["before"], layer)
                    require({p.name: digest(p) for p in protected} == initial, stage)
                    report[stage]["preserved"] = True
                    report[stage]["version"] = version
                    geometry.add(report[stage]["geometry_sha256"])
                    print(stage, report[stage], flush=True)
            require(len(geometry) == 1, geometry)
    finally:
        report["after"] = digest(source)
        save(out / "report.json", report)
        require(
            report["after"] == report["before"]
            and checksums(args.release, 3) == hashes
            and checksums(args.previous, len(old)) == old,
            report,
        )


if __name__ == "__main__":
    main()
