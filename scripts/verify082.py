"""Compare A01 and A07. Pass base, replay, plain, 8192, 2048, 32768 directories."""

import json
from pathlib import Path
import statistics
import sys

from PIL import Image, ImageChops


def read(directory, name):
    return json.loads((directory / (name + ".json")).read_bytes())


def schema(directory):
    return {entry["name"]: entry["inputSchema"] for entry in read(directory, "tools")}


def task_bytes(result):
    return (
        result["inspect_layer"]["bytes"]
        + result["parameters"]["bytes"]
        + sum(result["create_map_layout"]["sizes"][:3])
    )


def checked(directory, name, expected):
    value = read(directory, name)
    actual = len(
        json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    )
    assert actual == expected, (directory, name, expected, actual)
    return value


def check_limits(plain, directory, limit):
    report = read(directory, "baseline")
    assert report["unchanged"] and report["inputs"] == read(plain, "baseline")["inputs"]
    for name, key in (("inspect_layer", "fields"), ("parameters", "algorithms")):
        original = read(plain, name)[key]
        row = report[name]
        assert row["bytes"] <= limit
        result = checked(directory, name, row["bytes"])
        if not result["ok"]:
            assert name == "parameters" and limit == 2048 and result["truncated"]
            assert result["error"]["code"] == "RESPONSE_BUDGET_EXCEEDED"
            continue
        subset = result[key]
        assert subset and subset == original[: len(subset)]
        if len(subset) < len(original):
            assert result["truncated"] and result["details"]
    sizes = report["create_map_layout"]["sizes"]
    assert len(sizes) == 5 and max(sizes) <= limit
    for i, n in enumerate(sizes):
        original = read(plain, f"review{i}")
        result = checked(directory, f"review{i}", n)
        for key in ("ok", "review_required", "compliance_notice"):
            assert result[key] == original[key]
        for key in ("project_path", "quality_path", "comparison_path", "qpt_path"):
            path = Path(result[key])
            assert path.name == Path(original[key]).name and path.is_file()
        if limit < 32768:
            assert result["truncated"] and result["details"]
        for key in (
            "lost_labels",
            "export_ok",
            "warnings",
            "layout_problems",
            "unmet_preferences",
        ):
            assert (
                result["quality_loop"]["final"][key]
                == original["quality_loop"]["final"][key]
            )
    return [report["inspect_layer"]["bytes"], report["parameters"]["bytes"], sizes[:3]]


def compare(old, replay, plain, bounded, small, large):
    before, after = schema(old), schema(plain)
    assert len(before) == 17 and set(before) == set(after) == set(schema(bounded))
    delta = {}
    for name, contract in before.items():
        updated = after[name]
        assert contract.get("required") == updated.get("required"), name
        for key, spec in contract["properties"].items():
            assert spec == updated["properties"][key], (name, key)
        added = sorted(updated["properties"].keys() - contract["properties"].keys())
        if added:
            delta[name] = added
    a, legacy, b, c = [
        read(folder, "baseline") for folder in (old, replay, plain, bounded)
    ]
    for name in before:
        assert read(old, name).keys() <= read(replay, name).keys(), name
    assert legacy["unchanged"] and legacy["inputs"] == a["inputs"]
    for name in ("inspect_layer", "parameters"):
        checked(plain, name, b[name]["bytes"])
    for i, n in enumerate(b["create_map_layout"]["sizes"]):
        checked(plain, f"review{i}", n)
    for run in (a, legacy):
        for name in ("inspect_layer", "search_qgis_algorithms"):
            times = run[name]["times"]
            assert len(times) == 33 and sorted(times[3:])[28] == run[name]["p95"]
        assert len(run["create_map_layout"]["times"]) == 5
    for run in (a, legacy, b, c):
        assert all(run[k]["ok"] for k in before)
    assert b["unchanged"] and c["unchanged"]
    assert a["inputs"] == b["inputs"] == c["inputs"]
    for name in ("inspect_layer", "search_qgis_algorithms"):
        assert legacy[name]["p95"] <= a[name]["p95"] * 1.2 + 20, name
    medians = [
        statistics.median(run["create_map_layout"]["times"]) for run in (a, legacy)
    ]
    assert medians[1] <= medians[0] * 1.2 + 500
    assert task_bytes(c) <= task_bytes(b) * 0.6
    assert sum(b["skill_bytes"].values()) <= sum(a["skill_bytes"].values()) * 0.75
    limits = {
        limit: check_limits(plain, directory, limit)
        for limit, directory in ((2048, small), (8192, bounded), (32768, large))
    }
    for i in range(3):
        with (
            Image.open(plain / f"map{i}.png") as x,
            Image.open(bounded / f"map{i}.png") as y,
        ):
            assert x.size == y.size
            diff = ImageChops.difference(x.convert("RGBA"), y.convert("RGBA"))
            assert not any(channel.getbbox() for channel in diff.split())
    return {
        "optional_parameters": delta,
        "limits": limits,
        "response_bytes": [task_bytes(b), task_bytes(c)],
        "bytes_saved_percent": round(100 * (1 - task_bytes(c) / task_bytes(b)), 2),
        "skill_bytes": [sum(run["skill_bytes"].values()) for run in (a, b)],
        "identical_pngs": 3,
        "layout_medians_ms": medians,
    }


if __name__ == "__main__":
    print(json.dumps(compare(*map(Path, sys.argv[1:])), indent=2))
