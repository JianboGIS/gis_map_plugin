"""Fixed offline launcher for B03 reproducible GISMap recipes.

This script is copied verbatim as ``reproduce.py`` into exported recipe
bundles.  It never interprets natural language or executes arbitrary code from
``recipe.json``; it delegates exclusively to ``gismap_mcp.reproducibility_runner``
after running zero-write preflight checks (version, bundle checksums, step
allowlist, environment compatibility, input remapping & SHA-256 verification,
and empty output-directory enforcement).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4


def _parse_input_maps(raw_items: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in raw_items or []:
        if "=" not in item:
            raise ValueError(
                f"--input-map entry must be slot=path, got {item!r}"
            )
        key, value = item.split("=", 1)
        mapping[key.strip()] = value.strip()
    return mapping


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reproduce a frozen GISMap analysis/workflow recipe."
    )
    parser.add_argument(
        "--bundle-dir",
        default=None,
        help="Recipe bundle directory (defaults to this script's directory).",
    )
    parser.add_argument(
        "--input-root",
        default=None,
        help="Moved input root directory for remapping recipe input slots.",
    )
    parser.add_argument(
        "--input-map",
        action="append",
        default=None,
        help="Explicit slot=path override (repeatable), e.g. input_0=/path/a.geojson.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Fresh existing empty output directory for replayed outputs.",
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Run preflight checks only without writing any files.",
    )
    parser.add_argument(
        "--no-compare",
        action="store_true",
        help="Skip Section 4 comparison against expected_outputs.",
    )
    parser.add_argument(
        "--reference-dir",
        default=None,
        help="Optional original output directory for pairwise metadata comparison.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON result to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    bundle_dir = (
        Path(args.bundle_dir).expanduser().resolve()
        if args.bundle_dir
        else Path(__file__).resolve().parent
    )

    try:
        from gismap_mcp.reproducibility_bundle import preflight_recipe_bundle
        from gismap_mcp.reproducibility_recipe import RecipeError
        from gismap_mcp.reproducibility_runner import replay_recipe
    except ModuleNotFoundError as exc:
        err = {
            "ok": False,
            "error": {
                "code": "MISSING_DEPENDENCY",
                "message": f"gismap_mcp is not installed in this Python env: {exc}",
            },
        }
        if args.json:
            print(json.dumps(err, ensure_ascii=False, indent=2))
        else:
            print(err["error"]["message"], file=sys.stderr)
        return 2

    execute = not bool(args.plan_only)
    try:
        input_map = _parse_input_maps(args.input_map)
        if args.output_dir:
            output_dir = Path(args.output_dir).expanduser().resolve()
        elif execute:
            preflight_recipe_bundle(
                bundle_dir,
                output_dir=None,
                input_root=args.input_root,
                input_map=input_map or None,
                require_worker_env=False,
            )
            output_dir = (bundle_dir / f"reproduce_{uuid4().hex[:8]}").resolve()
            output_dir.mkdir(parents=False, exist_ok=False)
        else:
            raise RecipeError(
                "--output-dir (existing empty dir) is required with --plan-only",
                code="MISSING_PARAMETER",
            )
        result = replay_recipe(
            bundle_dir,
            output_dir=output_dir,
            input_root=args.input_root,
            input_map=input_map or None,
            execute=execute,
            compare=not bool(args.no_compare),
            reference_dir=args.reference_dir,
        )
    except (RecipeError, ValueError) as exc:
        code = getattr(exc, "code", "INVALID_PARAMETER")
        details = getattr(exc, "details", {})
        err = {
            "ok": False,
            "error": {"code": code, "message": str(exc), "details": details},
        }
        if args.json:
            print(json.dumps(err, ensure_ascii=False, indent=2))
        else:
            print(f"[{code}] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"ok={result.get('ok')} mode={result.get('mode')} "
            f"output_dir={result.get('output_dir')}"
        )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
