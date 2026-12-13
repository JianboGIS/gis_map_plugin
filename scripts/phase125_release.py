"""Stage only the Windows candidate's Python and client distributions."""

import argparse
import json
import tarfile
import zipfile
from pathlib import Path

if __package__:
    from . import phase12_release as base
else:
    import phase12_release as base


def verify(condition, label):
    if not condition:
        raise base.ReleaseError(label)


def build(root, out):
    project = base._parse_pyproject(root / "pyproject.toml")
    version = project["version"]
    src = root / "src"
    plugin = root / "plugin"
    readme = root / project["readme"]
    body = readme.read_text(encoding="utf8")
    client = json.loads((plugin / "plugin.json").read_bytes())
    verify(
        client["name"] == "gismap"
        and client["version"]
        == version
        == base._extract_string_literal(src / "gismap_mcp/__init__.py", "__version__"),
        "version",
    )
    files = base.PACKAGE_MODULES + base.PACKAGE_DATA
    base.check_allowlist(src, files, "package")
    base.check_allowlist(plugin, base.CLIENT_PLUGIN_FILES, "client")
    out.mkdir(parents=True, exist_ok=False)
    wheel = out / base._wheel_filename(project)
    sdist = out / base._sdist_filename(project)
    bundle = out / f"gismap-client-plugin-{version}.zip"
    base._build_wheel(project, src, body, wheel)
    base._build_sdist(project, root, src, readme, body, sdist)
    base._build_client_plugin(plugin, bundle)
    metadata = base._render_metadata(project, body).encode()
    dist = base._dist_info_name(project) + "/"
    with zipfile.ZipFile(wheel) as z:
        expected = list(files) + [
            dist + f
            for f in (
                "METADATA",
                "WHEEL",
                "entry_points.txt",
                "top_level.txt",
                "RECORD",
            )
        ]
        verify(sorted(z.namelist()) == sorted(expected), "wheel files")
        verify(z.read(dist + "METADATA") == metadata, "wheel metadata")
        for f in files:
            verify(z.read(f) == (src / f).read_bytes(), f)
        record = dist + "RECORD"
        lines = [
            base._record_entry(f, z.read(f)) for f in sorted(expected) if f != record
        ]
        verify(
            z.read(record).decode().splitlines() == lines + [record + ",,"], "RECORD"
        )
    with tarfile.open(sdist) as tar:
        prefix = sdist.name.removesuffix(".tar.gz") + "/"
        entries = {
            "PKG-INFO": metadata,
            "pyproject.toml": (root / "pyproject.toml").read_bytes(),
            project["readme"]: readme.read_bytes(),
        }
        entries.update({"src/" + f: (src / f).read_bytes() for f in files})
        verify(
            sorted(tar.getnames()) == sorted(prefix + f for f in entries), "sdist files"
        )
        for f, data in entries.items():
            verify(tar.extractfile(prefix + f).read() == data, f)
    with zipfile.ZipFile(bundle) as z:
        verify(sorted(z.namelist()) == sorted(base.CLIENT_PLUGIN_FILES), "client files")
        for f in base.CLIENT_PLUGIN_FILES:
            verify(z.read(f) == (plugin / f).read_bytes(), f)
    artifacts = {
        k: {
            "file": p.name,
            "sha256": base._sha256_file(p),
            "size": p.stat().st_size,
            "entries": len(base._archive_entries(p)),
        }
        for k, p in [("wheel", wheel), ("sdist", sdist), ("client_plugin", bundle)]
    }
    manifest = {
        "schema": "gismap-phase125-manifest/1",
        "versions": {"gismap_mcp": version, "client_plugin": version},
        "mcp_tool_count": base.MCP_TOOL_COUNT,
        "artifacts": artifacts,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8"
    )
    (out / "SHA256SUMS").write_text(
        "".join(f"{a['sha256']}  {a['file']}\n" for a in artifacts.values()),
        encoding="utf8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    build(Path(__file__).resolve().parents[1], parser.parse_args().out)
