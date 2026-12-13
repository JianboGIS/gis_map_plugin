from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import layout as api


class LayoutRender:
    """Prepare project layers, select a layout strategy and save its artifacts."""

    def __init__(self, params, variant):
        self.params = params
        self.variant = variant

    def render(self):
        self._load_layers()
        self._configure_panels()
        self._prepare_project()
        self._compose()
        return self._save()

    def _load_layers(self):
        self.library = api.load_presets()
        self.layers_spec = self.params.get("layers")
        if not self.layers_spec:
            raise api.LayoutError(
                "create_map_layout requires 'layers'", code="MISSING_PARAMETER"
            )
        if isinstance(self.layers_spec, (str, Mapping)):
            self.layers_spec = [self.layers_spec]
        if not isinstance(self.layers_spec, Sequence):
            raise api.LayoutError("'layers' must be a list", code="INVALID_PARAMETER")

        project_path = self.params.get("project_path") or self.params.get("output_path")
        if not project_path:
            raise api.LayoutError(
                "create_map_layout requires project_path", code="MISSING_PARAMETER"
            )
        self.target = Path(str(project_path)).expanduser()
        if self.target.suffix.lower() != ".qgz":
            self.target = self.target.with_suffix(".qgz")
        for raw in self.layers_spec:
            path, _ = api._layer_path(raw)
            if api._canonical(path) == api._canonical(self.target):
                raise api.LayoutError(
                    "project_path must not overwrite an input layer",
                    code="OUTPUT_OVERLAPS_INPUT",
                    details={"path": str(self.target)},
                )

        self.preset, self.template_path = api._resolve_preset(self.params, self.library)
        self.design = self.params.get("_design") or {}
        self.preset, self.automatic, self.journal = api.configure_preset(
            self.params,
            self.preset,
            variant=self.variant,
            template_path=self.template_path,
        )
        self.layers_spec = api.resolve_effective_layers(
            self.layers_spec,
            self.preset,
            automatic=self.automatic,
            journal=self.journal,
        )
        if (
            self.journal
            and self.preset.map.get("requires_statistics")
            and self.params.get("map_statistics") is None
        ):
            raise api.LayoutError(
                "journal_statistics requires map_statistics with a layer "
                "and class values",
                code="INVALID_PARAMETER",
            )
        self.layout_name = str(
            self.params.get("layout_name")
            or (self.preset.name if self.preset else self.target.stem)
        )

        self.scale_plan = None
        if self.params.get("scale_adaptive"):
            try:
                self.scale_plan = api._print_plan(
                    self.params,
                    self.preset,
                    self.layers_spec,
                    self.target,
                    self.automatic,
                    self.journal,
                )
            except (ValueError, RuntimeError, ImportError) as exc:
                raise api.LayoutError(str(exc), code="INVALID_PARAMETER") from exc
        self.loaded, self.layer_reports = api.load_project_layers(
            self.layers_spec,
            library=self.library,
            project_path=self.target,
            scale_plan=self.scale_plan,
        )
        if not self.loaded:
            raise api.LayoutError("No layers could be loaded", code="LAYER_LOAD_ERROR")
        self.visible = [
            layer
            for layer, report in zip(self.loaded, self.layer_reports)
            if report.get("visible", True)
        ]
        if not self.visible:
            self.visible = self.loaded
        self.legend_layers = [
            layer
            for layer, report in zip(self.loaded, self.layer_reports)
            if report.get("visible", True) and report.get("legend", True)
        ]

    def _configure_panels(self):
        self.panel_labels = (
            api.resolve_panel_labels(self.preset, self.params.get("panel_labels"))
            if self.preset
            else ()
        )
        self.panel_layer_indices = (
            api.resolve_panel_layer_indices(
                self.layers_spec,
                panel_count=self.preset.map_count,
                panel_labels=self.panel_labels,
                panel_layers=self.params.get("panel_layers"),
            )
            if self.preset is not None
            else []
        )
        self._check_panel_consistency()
        if self.panel_layer_indices:
            for index, indices in enumerate(self.panel_layer_indices):
                layer_reports_by_index = self.layer_reports
                for layer_index in indices:
                    if 0 <= layer_index < len(layer_reports_by_index):
                        layer_reports_by_index[layer_index].setdefault(
                            "panels", []
                        ).append(index)

    def _check_panel_consistency(self):
        self.panel_consistency: dict[str, Any] | None = None
        if self.journal and self.preset.map.get("shared_extent"):
            if self.panel_layer_indices and (
                len(self.panel_layer_indices) != self.preset.map_count
                or not all(self.panel_layer_indices)
            ):
                raise api.LayoutError(
                    "Series needs one nonempty layer list per map",
                    code="INVALID_PARAMETER",
                )
            boxes = self.params.get("panel_extents")
            if boxes and any(box != boxes[0] for box in boxes):
                raise api.LayoutError(
                    "Series panels require a common extent", code="INVALID_PARAMETER"
                )
            from .series_style import analyze_panel_compatibility

            analysis = analyze_panel_compatibility(
                self.loaded, self.panel_layer_indices, self.legend_layers
            )
            if not analysis["compatible"]:
                raise api.LayoutError(
                    analysis["summary_error"]
                    or "Series maps require matching raster ranges or vector "
                       "classes, breaks, colors and labels",
                    code="INVALID_PARAMETER",
                    details={"conflicts": analysis["conflicts"]},
                )
            self.legend_layers = analysis["legend_layers"]
            label_overrides = {
                self.loaded[idx].id(): lbl
                for idx, lbl in (analysis.get("shared_labels") or {}).items()
                if 0 <= idx < len(self.loaded) and hasattr(self.loaded[idx], "id")
            }
            self.panel_consistency = {
                "compatible": True,
                "shared_legend": bool(self.panel_layer_indices),
                "shared_extent": True,
                "panel_count": self.preset.map_count,
                "conflicts": [],
                **(
                    {"shared_label_overrides": label_overrides}
                    if label_overrides
                    else {}
                ),
            }
        elif self.preset and self.preset.map_count > 1 and self.panel_layer_indices:
            from .series_style import analyze_panel_compatibility

            analysis = analyze_panel_compatibility(
                self.loaded, self.panel_layer_indices, self.legend_layers
            )
            deduped = analysis["legend_layers"]
            shared = bool(
                self.automatic
                and analysis["compatible"]
                and len(deduped) < len(self.legend_layers)
            )
            label_overrides = {}
            if shared:
                self.legend_layers = deduped
                label_overrides = {
                    self.loaded[idx].id(): lbl
                    for idx, lbl in (analysis.get("shared_labels") or {}).items()
                    if 0 <= idx < len(self.loaded) and hasattr(self.loaded[idx], "id")
                }
                self.preset = replace(
                    self.preset,
                    legend={
                        **self.preset.legend,
                        "shared_external": True,
                        "filter_by_map": False,
                    },
                )
            self.panel_consistency = {
                "compatible": bool(analysis["compatible"]),
                "shared_legend": shared,
                "shared_extent": bool(self.preset.map.get("shared_extent")),
                "panel_count": self.preset.map_count,
                "conflicts": list(analysis["conflicts"]),
                **(
                    {"shared_label_overrides": label_overrides}
                    if label_overrides
                    else {}
                ),
            }

    def _prepare_project(self):
        from qgis.core import QgsProject

        api.build_project(self.loaded, self.target)
        self.project = QgsProject.instance()
        # Honour per-layer visibility in the layer tree (feeds the legend filter).
        tree = self.project.layerTreeRoot()
        for layer, report in zip(self.loaded, self.layer_reports):
            node = tree.findLayer(layer.id())
            if node is not None:
                node.setItemVisibilityChecked(bool(report.get("visible", True)))

        self.bbox_project = (
            self.scale_plan["bbox"]
            if self.scale_plan
            else api._bbox_from_layers(
                self.visible if self.automatic or self.journal else self.loaded,
                target_crs=self.loaded[0].crs(),
            )
        )
        self.bbox_wgs84 = api._to_wgs84_bbox(self.loaded)
        self.notice = api.compliance_notice(self.bbox_wgs84)
        self.title = self.params.get("title")
        self.subtitle = self.params.get("subtitle")
        self.footer = self.params.get("footer")
        if self.footer is None and not (
            self.preset and self.preset.map.get("smart_layout")
        ):
            self.footer = "QGISMap \u00b7 " + self.target.stem

        self.stats_config = self.params.get("map_statistics")
        self.is_ranked = (
            isinstance(self.stats_config, Mapping) and "ranked" in self.stats_config
        )
        self.adaptive_report: dict[str, Any] | None = None
        self.effective_title = self.title
        if (
            self.preset is not None
            and self.template_path is None
            and not self.is_ranked
        ):
            legend_profile = api._build_legend_profile(
                self.legend_layers,
                self.preset.font("legend_pt", 7.5),
                self.params.get("legend_title"),
            )
            adaptive_params = dict(
                self.params,
                title=self.title,
                subtitle=self.subtitle,
                footer=self.footer,
            )
            self.preset, self.adaptive_report = api.plan_adaptive_for_render(
                self.preset,
                adaptive_params,
                self.bbox_project,
                automatic=self.automatic,
                legend_profile=legend_profile,
                variant=self.variant,
            )
            if self.automatic:
                self.preset = replace(
                    self.preset, map={**self.preset.map, "automatic": True}
                )
            if (
                self.adaptive_report.get("title_plan", {}).get("wrapped")
                and isinstance(self.title, str)
                and "\n" not in self.title
            ):
                self.effective_title = self.adaptive_report["title_plan"]["text"]

    def _compose(self):
        if self.is_ranked:
            from .ranked import build
            try:
                ranked_config = self.stats_config["ranked"]
                if isinstance(ranked_config, dict) and "lang" in self.stats_config:
                    ranked_config = {"lang": self.stats_config["lang"], **ranked_config}
                self.layout, self.layout_report = build(
                    self.project,
                    self.loaded,
                    ranked_config,
                    self.layout_name,
                    self.title,
                    self.footer,
                    self.design,
                )
            except ValueError as exc:
                raise api.LayoutError(str(exc), code="INVALID_PARAMETER") from exc
        elif self.template_path is not None:
            if (
                self.params.get("panel_extents") is not None
                or self.params.get("map_statistics") is not None
            ):
                raise api.LayoutError(
                    "Panel extents and statistics require a preset layout",
                    code="INVALID_PARAMETER",
                )
            self.layout, self.layout_report = api.load_qpt_layout(
                self.project, str(self.template_path), layout_name=self.layout_name
            )
            api._bind_layout_layers(
                self.layout,
                self.visible,
                self.bbox_project,
                preset=self.preset,
                title=self.title,
                subtitle=self.subtitle,
            )
        else:
            assert self.preset is not None
            stats = self.params.get("map_statistics")
            stats_index = stats.get("layer") if isinstance(stats, Mapping) else None
            stats_path = next(
                (
                    entry["path"]
                    for entry in self.layer_reports
                    if entry["index"] == stats_index and entry.get("generalization")
                ),
                None,
            )
            layout_args = dict(
                layout_name=self.layout_name,
                title=self.effective_title,
                subtitle=self.subtitle,
                footer=self.footer,
                bbox=self.bbox_project,
                legend_title=self.params.get("legend_title"),
                visible_layers=self.visible,
                legend_layers=self.legend_layers,
                panel_labels=self.panel_labels or None,
                panel_layer_indices=self.panel_layer_indices or None,
                panel_extents=self.params.get("panel_extents"),
                map_statistics=self.params.get("map_statistics"),
                statistics_source=stats_path,
                lang=self.params.get("lang"),
                adaptive_plan=self.adaptive_report,
                panel_consistency=self.panel_consistency,
            )
            trial = api._inset_trial(
                self.preset,
                self.adaptive_report,
                automatic=self.automatic,
                constrained=bool(
                    stats
                    or self.scale_plan
                    or self.params.get("panel_extents")
                    or (self.variant or {}).get("review85")
                ),
            )
            if trial is not None:
                try:
                    self.layout, self.layout_report = api.build_layout(
                        self.project, trial, self.loaded, **layout_args
                    )
                    self.preset = trial
                except api._NoInsetSpace:
                    trial = None
            if trial is None:
                self.layout, self.layout_report = api.build_layout(
                    self.project, self.preset, self.loaded, **layout_args
                )

    def _save(self):
        from .print_quality import typography
        self.layout_report["typography"] = typography(self.layout, self.effective_title)
        if self.preset and self.params.get("_paper_style"):
            from .series_style import observe

            self.layout_report["paper_style"] = observe(
                self.layout, self.preset, self.layout_report
            )
        if self.preset and self.layout_report.get("panel_labels"):
            self.layout_report["panel_pt"] = self.preset.panel_label_pt
        self.project.layoutManager().addLayout(self.layout)
        if self.scale_plan:
            self.layout_report["print_scale"] = {
                "denominator": round(self.scale_plan["metres_per_mm"] * 1000),
                "metres_per_mm": self.scale_plan["metres_per_mm"],
                "frame_width_mm": self.scale_plan["width_mm"],
            }
        qpt_path = self.params.get("qpt_path")
        if not qpt_path:
            qpt_path = str(self.target.with_suffix(".qpt"))
        saved_qpt = api.save_qpt(self.layout, qpt_path)
        saved_project = api.save_project(self.project, self.target)
        api.turbo.set_loaded_project_sig(
            saved_project if self.template_path is None else None
        )
        report = {
            "project_path": saved_project,
            "output_paths": [
                entry["generalization"]["output_path"]
                for entry in self.layer_reports
                if entry.get("generalization")
            ],
            "qpt_path": saved_qpt,
            "layout_name": self.layout.name(),
            "preset": self.preset.name if self.preset else None,
            "automatic_layout": self.automatic,
            "template_path": str(self.template_path) if self.template_path else None,
            "layers": self.layer_reports,
            "visible_layers": [layer.name() for layer in self.visible],
            "layout": self.layout_report,
            "compliance_notice": self.notice,
            "relative_paths": True,
        }
        if self.notice:
            report["compliance_notice"]["map_review_required"] = True
        export_spec = self.params.get("export")
        if isinstance(export_spec, Mapping):
            exp_params = {
                **export_spec,
                "project_path": saved_project,
                "layout_name": self.layout.name(),
            }
            report["export"] = api.export_map(exp_params)
        return report
