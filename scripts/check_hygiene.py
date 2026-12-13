"""Check source size, encoding and current release references without QGIS."""

import ast
import json
from pathlib import Path

if __package__:
    from .release_inputs import _parse_pyproject
else:
    from release_inputs import _parse_pyproject


ROOT = Path(__file__).resolve().parents[1]


def sizes(name, text):
    tree = ast.parse(text, filename=name, feature_version=(3, 10))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield f"{name}:{node.name}", node.end_lineno - node.lineno + 1


def inspect_file(name, data, limits):
    if data.startswith(b"\xef\xbb\xbf") or b"\r" in data:
        yield f"{name} requires UTF-8 without BOM and LF endings"
    text = data.decode("utf-8-sig")
    if not name.endswith(".py") or not name.startswith(("scripts/", "src/")):
        return
    if len(text.splitlines()) > 1000:
        yield f"{name} exceeds 1000 lines"
    for key, length in sizes(name, text):
        limit = min(200, limits.get(key, 100))
        if length > limit:
            yield f"{key} has {length} lines (limit {limit})"


def check(root):
    limits = json.loads((root / "scripts/function_limits.json").read_bytes())
    project = _parse_pyproject(root / "pyproject.toml")
    if project["readme"] != "README.md":
        yield "Package description must come from README.md"
    for name in ("README.md", "docs/phase12-release.md", "docs/phase125-acceptance.md"):
        header = (root / name).read_text(encoding="utf8").splitlines()[:3]
        if project["version"] not in "\n".join(header):
            yield f"{name} has a stale release header"
    for name in ("agent.md", "README.md", "pyproject.toml"):
        yield from inspect_file(name, (root / name).read_bytes(), limits)
    for folder in ("src", "scripts", "tests", "docs", "plugin", ".github"):
        for path in (root / folder).rglob("*"):
            if path.suffix in {".py", ".md", ".yml", ".json", ".qpt"}:
                name = path.relative_to(root).as_posix()
                yield from inspect_file(name, path.read_bytes(), limits)


if __name__ == "__main__":
    errors = list(check(ROOT))
    if errors:
        raise SystemExit("\n".join(errors))
    print("Source budgets, UTF-8/LF and release references passed.")
