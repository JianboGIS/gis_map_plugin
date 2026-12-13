"""Rebuild an exported plan with GISMap installed. Uses a fresh output directory."""
import asyncio
from datetime import timedelta
import json
from pathlib import Path
from uuid import uuid4


async def reproduce(root):
    from mcp.shared.memory import create_connected_server_and_client_session
    from gismap_mcp.server import server

    plan = json.loads((root/"plan.json").read_text(encoding="utf8"))
    destination = root/("rebuild_"+uuid4().hex[:8])
    destination.mkdir()
    async with create_connected_server_and_client_session(
        server, read_timeout_seconds=timedelta(minutes=30)
    ) as client:
        for job in plan["jobs"]:
            job["project_path"] = str(destination/Path(job["project_path"]).name)
            job["quality_loop"].pop("vision",None)
            for layer in job["layers"]:
                path = (root/layer["path"]).resolve()
                if not path.is_relative_to((root/"data").resolve()):
                    raise ValueError("Input outside bundle")
                layer["path"] = str(path)
            result = await client.call_tool("create_map_layout",job)
            if not result.structuredContent or not result.structuredContent.get("ok"):
                raise RuntimeError(str(result.content)[:500])
            print(result.structuredContent["project_path"],flush=True)


if __name__ == "__main__":
    asyncio.run(reproduce(Path(__file__).resolve().parent))
