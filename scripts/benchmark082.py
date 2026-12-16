"""Capture comparable stdio evidence on Windows. Run from the repository root."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import statistics

if __package__:
    from . import phase12_release as rpc
else:
    import phase12_release as rpc


class StrictReader(rpc._LineReader):
    """Reject non-JSON stdout instead of tolerating a contaminated stream."""

    def read(self, timeout):
        raw = super().read(timeout)
        json.loads(raw.decode("utf-8"))
        self.frame_bytes = len(raw)
        return raw


def size(result):
    return len(
        json.dumps(
            result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    )


def cases(data, out):
    g, p, r = [str(data / n) for n in ["grid.gpkg", "points.gpkg", "values.tif"]]
    shape = dict(input_path=g)
    return {
        "check_qgis_environment": {},
        "inspect_layer": {
            "path": str(data / "wide.gpkg"),
            "include_invalid_geometry_count": False,
        },
        "reproject_layer": dict(**shape, target_crs="EPSG:4326"),
        "fix_geometries": shape,
        "buffer_layer": dict(input_path=p, distance_m=500),
        "clip_layer": dict(input_path=p, mask_path=g),
        "overlay_layers": dict(
            **shape, operation="intersection", overlay_path=str(data / "grid.shp")
        ),
        "spatial_join": dict(input_path=p, join_path=g),
        "kernel_density": dict(input_path=p, radius=800, pixel_size=100),
        "zonal_statistics": dict(polygon_path=g, raster_path=r),
        "raster_calculator": dict(layers={"pop": r}, expression='"pop@1" * 2'),
        "search_qgis_algorithms": {"keyword": "slope"},
        "run_qgis_algorithm": dict(
            algorithm_id="native:centroids", parameters={"INPUT": g}
        ),
        "list_cartography_presets": {},
        "style_layer": dict(
            **shape,
            style={
                "renderer": "bivariate",
                "fields": ["income", "risk"],
                "x_cuts": [1, 2],
                "y_cuts": [1, 2],
            },
            style_path=str(out / "test.qml"),
        ),
        "create_map_layout": dict(
            layers=[dict(path=g, style=dict(renderer="single", color="#50968D"))],
            quality_loop={"mode": "standard", "dpi": 150},
        ),
        "export_map": dict(
            project_path=str(out / "map0.qgz"),
            formats=["png"],
            dpi=150,
            output_dir=str(out / "exports"),
        ),
    }


def snapshot(folder):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.iterdir()
        if p.is_file()
    }


def measure(call, out, data, budget):
    tests = cases(data, out)
    report = {}
    assert set(tests) == rpc.EXPECTED_TOOLS
    for index, (name, params) in enumerate(tests.items()):
        args = dict(params)
        if index in range(2, 11) or index == 12:
            args["output_path"] = str(
                out / (name + (".tif" if index in (8, 10) else ".gpkg"))
            )
        loops = {
            "create_map_layout": 5,
            "inspect_layer": 33,
            "search_qgis_algorithms": 33,
        }.get(name, 1)
        if budget and loops > 1:
            args["max_response_bytes"] = budget
        times = []
        for i in range(loops):
            if index == 15:
                args["project_path"] = str(out / f"map{i}.qgz")
            res, ms, frame = call(name, args)
            times.append(ms)
            if index == 15:
                (out / f"review{i}.json").write_text(
                    json.dumps(res, ensure_ascii=False, allow_nan=False),
                    encoding="utf8",
                )
            if not i:
                report[name] = dict(
                    request=args.copy(),
                    bytes=size(res),
                    frame_bytes=frame,
                    ok=res.get("ok"),
                )
                (out / (name + ".json")).write_text(
                    json.dumps(res, ensure_ascii=False), encoding="utf8"
                )
                print(
                    name,
                    res.get("ok"),
                    size(res),
                    str(res.get("error", ""))[:350],
                    flush=True,
                )
            if not res.get("ok"):
                break
            if index == 15:
                report[name].setdefault("sizes", []).append(size(res))
        row = report[name]
        row.update(
            times=times, median=statistics.median(times[3:] if loops == 33 else times)
        )
        if len(times) == 33:
            row["p95"] = sorted(times[3:])[28]
    for q, args in [
        ("cn", dict(keyword="坡度")),
        ("parameters", dict(include_parameters=True)),
    ]:
        if budget:
            args["max_response_bytes"] = budget
        res, ms, frame = call("search_qgis_algorithms", args)
        report[q] = dict(
            bytes=size(res),
            frame_bytes=frame,
            count=res.get("count"),
            ms=ms,
            ok=res.get("ok"),
        )
        (out / (q + ".json")).write_text(
            json.dumps(res, ensure_ascii=False), encoding="utf8"
        )
    return report


def main():
    data = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2]).resolve()
    budget = int(sys.argv[3]) if len(sys.argv) > 3 else None
    out.mkdir(parents=True)
    before = snapshot(data)
    env = dict(os.environ, PYTHONUTF8="1", GISMAP_BACKEND="headless")
    with (
        (out / "stderr.log").open("wb") as log,
        subprocess.Popen(
            [Path(sys.executable).with_name("gismap-mcp.exe")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            env=env,
        ) as proc,
    ):
        reader = StrictReader(proc.stdout)
        ids = iter(range(1, 1000))

        def send(method, params):
            return rpc._send_rpc(proc, reader, next(ids), method, params, 180)

        def call(name, args):
            start = time.perf_counter()
            raw = send("tools/call", dict(name=name, arguments=args))
            ms = (time.perf_counter() - start) * 1000
            return (
                raw["result"].get("structuredContent")
                or json.loads(rpc._tool_call_text(raw)),
                ms,
                reader.frame_bytes,
            )

        try:
            send(
                "initialize",
                dict(
                    protocolVersion=rpc.MCP_PROTOCOL_VERSION,
                    capabilities={},
                    clientInfo=dict(name="baseline", version="1"),
                ),
            )
            proc.stdin.write(
                b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            )
            proc.stdin.flush()
            tools = send("tools/list", {})["result"]["tools"]
            (out / "tools.json").write_text(
                json.dumps(tools, ensure_ascii=False, indent=2), encoding="utf8"
            )
            report = measure(call, out, data, budget)
        finally:
            proc.stdin.close()
            proc.wait(30)
    report["inputs"] = before
    report["unchanged"] = before == snapshot(data)
    report["skill_bytes"] = {
        str(p): p.stat().st_size
        for p in [
            Path("plugin/rules/AGENTS.md"),
            *Path("plugin/skills").glob("*/SKILL.md"),
        ]
    }
    (out / "baseline.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8"
    )
    assert report["unchanged"] and all(report[k]["ok"] for k in rpc.EXPECTED_TOOLS)


if __name__ == "__main__":
    main()
