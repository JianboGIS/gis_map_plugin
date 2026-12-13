# Paper gallery, mixed figures and print review

Use the existing create_map_layout tool with role-tagged layers. This example
belongs inside quality_loop.paper. Keep the class codes and workflow grounded
in the supplied research. See layout-guide.md for layer roles.

```json
{
  "request": "肖家镇水稻种植类型空间分布与双季稻面积统计",
  "figures": ["zoning", "analysis"],
  "region": "2026 年祁阳市肖家镇",
  "metric": "水稻种植类型",
  "values": [1],
  "label": "双季稻",
  "gallery": "F:/AI/Skills/scientific-figures/gallery",
  "example": "D:/study/approved.png",
  "board": {
    "steps": ["读取 10 m 分类栅格", "筛选有效像元", "按种植类型汇总面积", "计算各类型占比"]
  },
  "print": {"width_mm": 180, "max_height_mm": 250, "min_pt": 6.5, "dpi": 600}
}
```

## Choose a reference

Use gallery for a local scientific-figures catalog directory or catalog.json.
The plugin searches GIS titles, captions and highlights. With an existing local
example PNG, JPEG or WebP it also compares SqueezeNet image features pooled over
the image and a 3 × 3 grid. Omit example for a text-only search. Explicit
references take priority. Inspect style.matches and style.visual_search in
plan.json for provenance, including any text-only fallback. Match scores apply
within the query. They do not measure scientific validity.

For visual matching, install the project's optional visual dependency in the
MCP Python environment. Run `python scripts/install_visual_index.py` from
the project once to download and verify the ONNX Model Zoo SqueezeNet 1.1
weights. GISMAP_VISUAL_MODEL can select a local copy with the same hash.
The local SQLite descriptor cache stores at most 512 content hashes and vectors.
It stores no source images. The bundled rebuild uses the selected settings and
needs neither the gallery nor OpenCV.

Keep design_review local by default. Set design_review to sampling only when
the user wants the MCP host model to see one reference preview and the research
brief. The model may choose module order and side through one bounded request.
Check style.advice for the response or fallback. quality_loop.vision reviews the
actual result separately and may trigger additional revisions.

## Compose and check

For an analysis figure, board.modules accepts a unique ordered subset of
summary, bars and workflow. Supply 2 to 5 short steps for workflow. Right
placement reserves 59 mm for a side column. Bottom placement wraps to stacked
modules on narrow pages. Omit placement for automatic choice. Steps are
descriptive and do not execute analysis. Use the ordinary analysis layout
without board when requesting a terrain profile or marginal plots.

The print object sets actual width and DPI, with height and measured minimum
font size checked after export. The example uses illustrative project targets.
Use the target journal's supplied numbers. Inspect preflight.json and
consistency.json, the final PNG and editable QGIS project. Check PDF embedding,
permissions, study boundaries and journal-specific rules manually. Reference
images and local feedback are not included in the delivery archive.

## Learn from explicit feedback

Use the GISMap Python environment. Replace the example folder with the
extracted paper folder containing plan.json. Only record feedback that the
user explicitly gives on the composition. Do not count successful exports as
approval. Never infer a positive vote from a request for a further revision.

```text
python -m gismap_mcp.gallery search F:/AI/Skills/scientific-figures/gallery --query "水稻分布"
python -m gismap_mcp.gallery approve D:/study/figure_set
python -m gismap_mcp.gallery avoid D:/study/figure_set
python -m gismap_mcp.gallery forget D:/study/figure_set
python -m gismap_mcp.gallery recall "水稻分布"
```

Local paper_cases.sqlite3 stores topic tokens, reference ID, module order,
placement and a vote. Matching uses token overlap and bounded reranking.
Repeating a vote replaces it. A specific request takes priority. Use
paper.memory=false to bypass case recall for one set. Individual recipe
preferences remain available independently.
