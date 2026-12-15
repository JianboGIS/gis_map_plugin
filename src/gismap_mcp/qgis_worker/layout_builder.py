from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import LayoutPreset

from . import layout as api
from .layout_panels import add_panel


class LayoutBuilder:
    """Mutable state for one preset layout, including a single inset trial."""

    def __init__(
        self,
        project,
        preset: LayoutPreset,
        layers: Sequence[Any],
        *,
        layout_name: str,
        title: str | None = None,
        subtitle: str | None = None,
        footer: str | None = None,
        bbox: Sequence[float] | None = None,
        legend_title: str | None = None,
        visible_layers: Sequence[Any] | None = None,
        legend_layers: Sequence[Any] | None = None,
        panel_labels: Sequence[str] | str | None = None,
        panel_layer_indices: Sequence[Sequence[int]] | None = None,
        panel_extents: Sequence[Sequence[float] | None] | None = None,
        map_statistics: Mapping[str, Any] | None = None,
        statistics_source: str | None = None,
        lang: str | None = None,
        adaptive_plan: Mapping[str, Any] | None = None,
        panel_consistency: Mapping[str, Any] | None = None,
    ):
        self.project = project
        self.preset = preset
        self.layers = layers
        self.layout_name = layout_name
        self.title = title
        self.subtitle = subtitle
        self.footer = footer
        self.bbox = bbox
        self.legend_title = legend_title
        self.visible_layers = visible_layers
        self.legend_layers = legend_layers
        self.panel_labels = panel_labels
        self.panel_layer_indices = panel_layer_indices
        self.panel_extents = panel_extents
        self.map_statistics = map_statistics
        self.statistics_source = statistics_source
        self.lang = lang
        self.adaptive_plan = adaptive_plan
        self.panel_consistency = panel_consistency

    def build(self):
        self._prepare_page()
        self._prepare_maps()
        for index, rect in enumerate(self.map_rects):
            add_panel(self, index, rect)
        self._align_panels()
        if self.charts and len(self.map_rects) > 1:
            self._panel_statistics()
        self._try_insets()
        self._finish_legend()
        self._measure_content()
        self._analysis_rows()
        self._board()
        self._page_labels()
        self._locator()
        return self._report()

    def _configure_statistics(self):
        from . import map_charts
        self.map_charts = map_charts

        if not isinstance(self.map_statistics, Mapping):
            raise api.LayoutError(
                "map_statistics must be an object", code="INVALID_PARAMETER"
            )
        multi_panel_stats = self.preset.map_count > 1
        if not multi_panel_stats and not self.smart:
            raise api.LayoutError(
                "map_statistics needs a single smart map preset",
                code="INVALID_PARAMETER",
            )
        default_charts = (
            (["board"] if self.map_statistics.get("board") else ["bars"])
            if multi_panel_stats
            else ["donut", "marginals"]
        )
        self.charts = self.map_statistics.get("charts", default_charts)
        self.source = self.map_statistics.get("layer")
        if (
            not multi_panel_stats
            and self.preset.map.get("automatic")
            and "charts" not in self.map_statistics
            and isinstance(self.source, int)
            and 0 <= self.source < len(self.layers)
        ):
            from qgis.core import QgsPalettedRasterRenderer

            renderer = self.layers[self.source].renderer()
            if isinstance(renderer, QgsPalettedRasterRenderer):
                # Avoid a crowded ring of percentages for many classes.
                self.charts = (
                    ["donut"] if len(renderer.classes()) <= 6 else ["marginals"]
                )
        if (
            not isinstance(self.charts, list)
            or not self.charts
            or any(
                chart not in ("donut", "marginals", "bars", "profile", "board")
                for chart in self.charts
            )
            or not isinstance(self.source, int)
            or not 0 <= self.source < len(self.layers)
        ):
            raise api.LayoutError(
                "Invalid statistics charts or layer index", code="INVALID_PARAMETER"
            )
        if multi_panel_stats and any(
            chart in ("donut", "marginals") for chart in self.charts
        ):
            raise api.LayoutError(
                "Multi-panel map_statistics supports charts=['board'], ['bars'], "
                    "or ['bars', 'profile'] "
                "(not single-map 'donut' or 'marginals')",
                code="INVALID_PARAMETER",
            )
        if "marginals" in self.charts:
            self.preset = replace(
                self.preset,
                page={
                    **self.preset.page,
                    "width_mm": self.preset.width_mm + 26,
                    "height_mm": self.preset.height_mm + 26,
                },
                margins_mm={
                    **self.preset.margins_mm,
                    "left": self.preset.margins_mm["left"] + 26,
                },
                title={
                    **self.preset.title,
                    "visible": True,
                    "height_mm": self.original_title_height + 26,
                },
            )
        if "board" in self.charts and not self.map_statistics.get("board"):
            raise api.LayoutError(
                "Provide analysis board settings", code="INVALID_PARAMETER"
            )

    def _prepare_page(self):
        from qgis.core import QgsPrintLayout

        self.layout = QgsPrintLayout(self.project)
        self.layout.initializeDefaults()
        self.layout.setName(self.layout_name)
        self.page = self.layout.pageCollection().page(0)
        self.smart = (
            self.preset.map.get("smart_layout", False)
            and (
                self.preset.rows == 1
                or (
                    self.preset.map.get("automatic")
                    and self.preset.columns == 1
                    and self.preset.rows == 2
                )
            )
            and (
                self.preset.legend.get("position") == "bottom"
                or (
                    self.preset.map.get("automatic")
                    and self.preset.legend.get("position") == "right"
                )
            )
        )
        self.charts = []
        self.summary = None
        self.source = None
        self.original_title_height = self.preset.title.get("height_mm", 8)
        if self.map_statistics is not None:
            self._configure_statistics()
        if self.smart:
            self.preset = replace(
                self.preset,
                subtitle={
                    **self.preset.subtitle,
                    "visible": bool(self.subtitle)
                    and self.preset.subtitle.get("visible"),
                },
                footer={
                    **self.preset.footer,
                    "visible": bool(self.footer) and self.preset.footer.get("visible"),
                },
                grid={
                    **self.preset.grid,
                    "frame": "interior_ticks",
                    "frame_width_mm": 1.7,
                    "frame_pen_mm": self.preset.map.get("reference_pen_mm", 0.24),
                },
            )
        self.page.setPageSize(api._size(self.preset.width_mm, self.preset.height_mm))
        # QGIS 3.44 QgsLayoutItemPage has no setPageMargins(); margins are applied
        # per-item through the preset geometry below (ISSUE-020).

    def _prepare_maps(self):
        self.layers = list(self.layers)
        self.visible_layers = (
            list(self.visible_layers)
            if self.visible_layers is not None
            else self.layers
        )
        self.trial_inset = self.preset.legend.get("_trial_inset", False)
        self.map_rects = api.map_cell_rects(
            replace(self.preset, legend={"visible": False})
            if self.trial_inset
            else self.preset
        )
        self.panel_texts = api.resolve_panel_labels(self.preset, self.panel_labels)
        if len(self.map_rects) > 1 and self.charts and not self.panel_texts:
            self.panel_texts = tuple(
                f"({chr(97 + i)})" for i in range(len(self.map_rects))
            )
        self.detail_colors = self.preset.map.get("detail_colors", [])
        self.below = self.preset.panel_label_style.get("position") == "below"
        self.caption_space = (
            6.5 if (self.smart or self.below) and self.panel_texts else 0
        )
        if self.below:
            for rect in self.map_rects:
                rect["height_mm"] -= self.caption_space
        # Leave room for the scale and arrow outside the outermost labelled
        # points on narrow pages. Explicit panel extents bypass this padding.
        if (self.preset.map.get("automatic") and len(self.map_rects) == 1
                and self.map_rects[0]["width_mm"] < 80 and not self.panel_extents
                and any(getattr(layer, "labelsEnabled", lambda: False)()
                        and getattr(layer, "geometryType", lambda: None)() == 0
                        for layer in self.visible_layers)):
            padding = max(0.20, float(self.preset.map.get("extent_padding", 0.03)))
            self.preset = replace(
                self.preset, map={**self.preset.map, "extent_padding": padding}
            )
        self.extents = api.resolve_panel_extents(
            self.preset,
            self.map_rects,
            self.bbox or api._bbox_from_layers(self.layers),
            self.panel_extents,
        )
        self.masks = []
        self.leader_obstacles = (
            [] if self.preset.map.get("detail_leaders") and self.detail_colors else None
        )
        self.map_reports: list[dict[str, Any]] = []
        self.panel_reports: list[dict[str, Any]] = []
        self.map_items = []
        self.adjustments = []
        self.series = self.preset.map.get("shared_extent") and len(self.map_rects) > 1

    def _align_panels(self):
        if self.series:
            api._position_series(
                self.map_items, self.map_reports, self.masks, self.preset.columns
            )
        elif self.smart:
            api._align_comparison_ticks(
                self.map_items,
                self.map_reports,
                vertical=(self.preset.rows > 1 and self.preset.columns == 1),
            )

    def _panel_statistics(self):
        if self.charts and len(self.map_rects) > 1:
            try:
                attribution = self.map_charts.resolve_statistics_attribution(
                    self.source,
                    self.layers,
                    [m.layers() for m in self.map_items],
                    self.extents,
                    [m.crs().authid() for m in self.map_items],
                    self.panel_texts,
                )
                target_idx = int(attribution["target_panel_index"])
                self.summary = self.map_charts.raster_summary(
                    self.layers[self.source],
                    self.map_statistics,
                    self.extents[target_idx],
                    self.map_items[target_idx].crs(),
                    self.statistics_source,
                )
                for key, val in attribution.items():
                    if key != "target_panel_index":
                        self.summary[key] = val
                if "profile" in self.charts:
                    if any(
                        not all(
                            math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
                            for a, b in zip(self.extents[0], ext)
                        )
                        for ext in self.extents[1:]
                    ):
                        raise ValueError(
                            "Multi-panel elevation profile requires "
                            "a shared extent across panels"
                        )
                    self.summary["profile"] = self.map_charts.elevation_profile(
                        self.layers,
                        self.map_statistics.get("profile"),
                        self.extents[target_idx],
                        self.map_items[target_idx].crs(),
                    )
                    self.map_charts.mark_profile(
                        self.layout,
                        self.summary["profile"],
                        self.map_rects[target_idx],
                        self.extents[target_idx],
                        self.masks[target_idx],
                    )
            except (ValueError, RuntimeError) as exc:
                raise api.LayoutError(str(exc), code="INVALID_PARAMETER") from exc
            self.summary["charts"] = self.charts
            # Compute read-only per-panel summaries when every panel has a compatible
            # paletted thematic raster sharing the same extent and CRS.
            if self.summary.get("scope") == "single_panel" and self.preset.map.get(
                "shared_extent"
            ):
                from qgis.core import QgsPalettedRasterRenderer

                per_panel: list[dict[str, Any]] = []
                try:
                    for p_idx, m_item in enumerate(self.map_items):
                        cand = next(
                            (
                                lyr
                                for lyr in m_item.layers()
                                if isinstance(lyr.renderer(), QgsPalettedRasterRenderer)
                            ),
                            None,
                        )
                        if cand is None:
                            per_panel = []
                            break
                        p_sum = self.map_charts.raster_summary(
                            cand, self.map_statistics, self.extents[p_idx], m_item.crs()
                        )
                        per_panel.append(
                            {
                                "panel_index": p_idx,
                                "panel": self.panel_texts[p_idx]
                                if p_idx < len(self.panel_texts)
                                else f"({chr(97 + p_idx)})",
                                "layer": cand.name(),
                                "area_km2": p_sum["area_km2"],
                                "selected_km2": p_sum["selected_km2"],
                                "selected_percent": p_sum["selected_percent"],
                                "classes": p_sum["classes"],
                            }
                        )
                except (ValueError, RuntimeError):
                    per_panel = []
                if len(per_panel) == len(self.map_items):
                    self.summary["panel_summaries"] = per_panel

    def _try_insets(self):
        self.legend_report: dict[str, Any] = {"visible": False}
        self.strip = api.legend_rect(self.preset)
        if self.smart:
            self.strip["y_mm"] += self.caption_space
        self.inset_legends = []
        self.inset_count = 1 if self.detail_colors else len(self.map_items)
        if (
            (self.smart or self.detail_colors)
            and self.preset.legend.get("visible", True)
            and not self.preset.legend.get("external_only")
            and not self.preset.legend.get("shared_external")
        ):
            for map_item, rect, mask in zip(
                self.map_items[: self.inset_count], self.map_rects, self.masks
            ):
                if mask is None:
                    break
                panel = map_item.layers()
                allowed = (
                    self.visible_layers
                    if self.legend_layers is None
                    else self.legend_layers
                )
                shown = (
                    allowed
                    if self.detail_colors
                    else [layer for layer in allowed if layer in panel]
                )
                compact = replace(
                    self.preset, legend={**self.preset.legend, "column_space_mm": 3}
                )
                if (
                    "donut" in self.charts
                    and compact.legend.get("explicit_columns") is None
                ):
                    compact = replace(compact, legend={**compact.legend, "columns": 1})
                # Prefer the original typography. Only compact the legend when its
                # measured content will not fit the rendered opening.
                fit = self.preset.legend.get("fit_space")
                side = self.preset.legend.get("inset_side")
                spacious = self.adaptive or side == "bottom-right"
                if spacious:
                    spacious_updates = {"row_gap_mm": 1.5, "box_space_mm": .6}
                    if compact.legend.get("explicit_columns") is None:
                        spacious_updates["columns"] = 1
                    compact = replace(
                        compact, legend={**compact.legend, **spacious_updates}
                    )
                result = self._fit_inset(
                    map_item, rect, mask, shown, compact, fit, side, spacious
                )
                if result is None:
                    break
                self.inset_legends.append(result)

    def _fit_inset(self, map_item, rect, mask, shown, compact, fit, side, spacious):
        for gap in (
            (None, 1.5, 1.2, 0.95, 0.75)
            if fit and not self.trial_inset
            else (None,)
        ):
            attempt = compact
            if gap is not None:
                small_pt = (max(6.5, compact.font("legend_pt", 8) - (1.5-gap)*2)
                            if spacious else 6.2)
                cols = compact.legend.get("explicit_columns") or 2
                attempt = replace(
                    compact,
                    fonts={**compact.fonts, "legend_pt": small_pt},
                    legend={
                        **compact.legend,
                        "columns": cols,
                        "row_gap_mm": gap,
                        "column_space_mm": 2,
                        "box_space_mm": 0.15,
                        "symbol_height_mm": 1.8,
                        "symbol_width_mm": 3,
                    },
                )
            bounds = (
                dict(self.strip, height_mm=rect["height_mm"] * 0.45)
                if spacious or self.trial_inset
                else self.strip
            )
            info = api._add_legend(
                self.layout,
                map_item,
                attempt,
                bounds,
                visible_layers=self.layers,
                legend_layers=shown,
                title=self.legend_title,
                lang=self.lang,
            )
            item = info.pop("_item", None)
            extra_items = info.pop("_extra_items", None) or []
            if item is None:
                for extra in extra_items:
                    self.layout.removeLayoutItem(extra)
                break
            width = (info.get("content_width_mm") or self.strip["width_mm"]) + 1
            height = info["height_mm"]
            if self.trial_inset and (
                not info.get("content_width_mm")
                or height > bounds["height_mm"]
                or info["legend_pt"] < round(attempt.font("legend_pt", 8), 2)
            ):
                self.layout.removeLayoutItem(item)
                for extra in extra_items:
                    self.layout.removeLayoutItem(extra)
                item = None
                extra_items = []
                break
            opening = api._legend_opening(
                mask, width, height, side,
                self.preset.legend.get("target", (.20, .74)),
                allow_upper=not side and (self.trial_inset or not fit),
            )
            if opening:
                x = rect["x_mm"] + opening.pop("left")
                y = rect["y_mm"] + opening.pop("top")
                dx = x - float(info.get("x_mm", 0.0))
                dy = y - float(info.get("y_mm", 0.0))
                if extra_items:
                    for sub in (item, *extra_items):
                        pos = sub.pagePositionWithUnits()
                        sub.attemptMove(
                            api._point(float(pos.x()) + dx, float(pos.y()) + dy)
                        )
                else:
                    item.attemptMove(api._point(x, y))
                info.update(placement="inside", x_mm=x, y_mm=y, **opening)
            placed = bool(opening)
            if placed:
                if gap is not None:
                    info["row_gap_mm"] = gap
                break
            self.layout.removeLayoutItem(item)
            for extra in extra_items:
                self.layout.removeLayoutItem(extra)
            item = None
            extra_items = []
        if item is None:
            return None
        if not extra_items:
            item.attemptResize(api._size(width, height))
        info["width_mm"] = width
        info["_extra_items"] = extra_items
        return item, info

    def _finish_legend(self):
        self.removed_height = 0
        if self.map_items and len(self.inset_legends) == self.inset_count:
            for report, (_, info) in zip(self.map_reports, self.inset_legends):
                info.pop("_extra_items", None)
                report["legend"] = info
            self.legend_report = self.inset_legends[0][1]
            map_bottom = max(
                rect["y_mm"] + rect["height_mm"] for rect in self.map_rects
            )
            self.removed_height = (
                api.footer_rect(self.preset)["y_mm"]
                - map_bottom
                - float(self.preset.grid.get("annotation_margin_mm", 4))
            )
        elif self.map_items:
            if self.trial_inset:
                self.layout.deleteLater()
                raise api._NoInsetSpace
            for item, info in self.inset_legends:
                self.layout.removeLayoutItem(item)
                for extra in info.pop("_extra_items", None) or []:
                    self.layout.removeLayoutItem(extra)
            ext_preset = self.preset
            if (self.smart or self.preset.map.get("automatic")) and str(
                self.preset.legend.get("position") or "bottom"
            ).lower() == "bottom":
                ext_legend = dict(self.preset.legend)
                if ext_legend.get("explicit_columns") is None:
                    ext_legend.setdefault("columns_auto", True)
                    ext_legend.setdefault("column_space_mm", 4.0)
                ext_legend.setdefault("horizontal_align", "center")
                ext_preset = replace(self.preset, legend=ext_legend)
            shared_label_overrides = (
                self.panel_consistency.get("shared_label_overrides")
                if isinstance(self.panel_consistency, Mapping)
                else None
            )
            self.legend_report = api._add_legend(
                self.layout,
                self.map_items[0],
                ext_preset,
                self.strip,
                visible_layers=self.visible_layers,
                legend_layers=self.legend_layers,
                title=self.legend_title,
                lang=self.lang,
                label_overrides=shared_label_overrides,
            )
            self.legend_report.pop("_item", None)
            self.legend_report.pop("_extra_items", None)
            if self.legend_title:
                self.legend_report["title"] = self.legend_title
            # Trim dead vertical space below a compact multi-column bottom legend.
            if (
                self.smart
                and str(ext_preset.legend.get("position") or "bottom").lower()
                == "bottom"
                and self.legend_report.get("visible")
            ):
                leg_bottom = float(self.legend_report["y_mm"]) + float(
                    self.legend_report["height_mm"]
                )
                target_bottom = api.footer_rect(self.preset)["y_mm"] - 2.0
                if target_bottom - leg_bottom > 4.0:
                    self.removed_height = round(target_bottom - leg_bottom, 2)

    def _measure_content(self):
        if "donut" in self.charts:
            rect, mask = self.map_rects[0], self.masks[0]
            preferred = (30, rect["height_mm"] - 56)
            position = (
                api._empty_position(mask, 40, 35, preferred)
                if mask is not None
                else None
            )
            if position:
                x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
            else:
                x, y = self.preset.width_mm, rect["y_mm"]
                self.preset = replace(
                    self.preset,
                    page={**self.preset.page, "width_mm": self.preset.width_mm + 50},
                    margins_mm={
                        **self.preset.margins_mm,
                        "right": self.preset.margins_mm["right"] + 50,
                    },
                )
            self.map_charts.donut(self.layout, self.summary, x, y)
            self.summary["donut_placement"] = "inside" if position else "outside"

        self.content_bottom_mm = 0.0
        grid_cfg = self.preset.grid if isinstance(self.preset.grid, Mapping) else {}
        grid_pad = (
            float(grid_cfg.get("annotation_margin_mm", 4.0) or 0.0)
            if grid_cfg.get("visible", True) and grid_cfg.get("annotations", True)
            else 0.0
        )
        for idx, rect in enumerate(self.map_rects):
            sides = api._grid_annotation_sides(self.preset, idx, len(self.map_rects))
            pad_b = (
                grid_pad
                if (self.map_reports[idx]["grid"].get("enabled") and "bottom" in sides)
                else 0.0
            )
            self.content_bottom_mm = max(
                self.content_bottom_mm,
                float(rect["y_mm"]) + float(rect["height_mm"]) + pad_b,
            )
        for pr in self.panel_reports:
            pbox = pr.get("rect_mm")
            if pr.get("visible") and isinstance(pbox, Mapping):
                self.content_bottom_mm = max(
                    self.content_bottom_mm,
                    float(pbox["y_mm"]) + float(pbox["height_mm"]),
                )
        if (
            self.legend_report.get("visible")
            and "y_mm" in self.legend_report
            and "height_mm" in self.legend_report
        ):
            self.content_bottom_mm = max(
                self.content_bottom_mm,
                float(self.legend_report["y_mm"])
                + float(self.legend_report["height_mm"]),
            )
        self.footer_reserve = (
            float((self.preset.footer or {}).get("height_mm", 6.0)) + 2.0
            if ((self.preset.footer or {}).get("visible") and self.footer)
            else 0.0
        )

    def _analysis_rows(self):
        if self.smart or (self.detail_colors and self.removed_height):
            height = self.preset.height_mm + self.caption_space - self.removed_height
            if "bars" in self.charts or "profile" in self.charts:
                row = max(
                    46,
                    10 + 5 * len(self.summary["classes"])
                    if "bars" in self.charts
                    else 0,
                )
                if self.preset.width_mm < (
                    140 if "bars" in self.charts and "profile" in self.charts else 85
                ):
                    raise api.LayoutError(
                        "Choose a wider preset for analysis charts",
                        code="INVALID_PARAMETER",
                    )
                large = self.map_statistics.get("chart_size") == "large"
                if large:
                    row += 12
                if len(self.map_rects) > 1:
                    row_y = max(height - 6.0, self.content_bottom_mm + 3.0)
                    self.map_charts.analysis_row(
                        self.layout,
                        self.summary,
                        self.preset.width_mm,
                        row_y,
                        row,
                        large,
                        start_panel_index=len(self.map_rects),
                        panel_labels=self.panel_texts,
                    )
                    height = max(height + row, row_y + row + self.footer_reserve + 4.0)
                else:
                    self.map_charts.analysis_row(
                        self.layout,
                        self.summary,
                        self.preset.width_mm,
                        height - 6,
                        row,
                        large,
                    )
                    height += row
            else:
                bottom_margin = float((self.preset.margins_mm or {}).get("bottom", 5.0))
                min_needed = (
                    self.content_bottom_mm + self.footer_reserve + bottom_margin
                )
                if min_needed > height:
                    height = round(min_needed, 2)
            self.preset = replace(
                self.preset, page={**self.preset.page, "height_mm": height}
            )
            self.page.setPageSize(api._size(self.preset.width_mm, height))
        elif len(self.map_rects) > 1 and (
            "bars" in self.charts or "profile" in self.charts
        ):
            row = max(
                46,
                10 + 5 * len(self.summary["classes"]) if "bars" in self.charts else 0,
            )
            if self.preset.width_mm < (
                140 if "bars" in self.charts and "profile" in self.charts else 85
            ):
                raise api.LayoutError(
                    "Choose a wider preset for analysis charts",
                    code="INVALID_PARAMETER",
                )
            large = self.map_statistics.get("chart_size") == "large"
            if large:
                row += 12
            row_y = self.content_bottom_mm + 3.0
            self.map_charts.analysis_row(
                self.layout,
                self.summary,
                self.preset.width_mm,
                row_y,
                row,
                large,
                start_panel_index=len(self.map_rects),
                panel_labels=self.panel_texts,
            )
            height = max(self.preset.height_mm, row_y + row + self.footer_reserve + 4.0)
            self.preset = replace(
                self.preset, page={**self.preset.page, "height_mm": height}
            )
            self.page.setPageSize(api._size(self.preset.width_mm, height))

        if "marginals" in self.charts:
            self.preset = replace(
                self.preset,
                title={**self.preset.title, "height_mm": self.original_title_height},
            )

    def _board(self):
        if "board" in self.charts:
            from .board import draw
            try:
                if len(self.map_rects) > 1:
                    top_y = min(float(r["y_mm"]) for r in self.map_rects)
                    grid_h = (
                        max(
                            float(r["y_mm"]) + float(r["height_mm"])
                            for r in self.map_rects
                        )
                        - top_y
                    )
                    if (
                        self.preset.height_mm
                        < self.content_bottom_mm + self.footer_reserve + 4.5
                    ):
                        self.preset = replace(
                            self.preset,
                            page={
                                **self.preset.page,
                                "height_mm": round(
                                    self.content_bottom_mm + self.footer_reserve + 4.5,
                                    2,
                                ),
                            },
                        )
                    self.preset = draw(
                        self.layout,
                        self.preset,
                        self.map_rects[0],
                        self.summary,
                        self.map_statistics["board"],
                        start_panel_index=len(self.map_rects),
                        panel_labels=self.panel_texts,
                        anchor_y_mm=self.content_bottom_mm + 4.5,
                        top_y_mm=top_y,
                        grid_height_mm=grid_h,
                        footer_reserve_mm=self.footer_reserve,
                    )
                else:
                    self.preset = draw(
                        self.layout,
                        self.preset,
                        self.map_rects[0],
                        self.summary,
                        self.map_statistics["board"],
                        footer_reserve_mm=self.footer_reserve,
                    )
            except ValueError as exc:
                raise api.LayoutError(str(exc), code="INVALID_PARAMETER") from exc

    def _page_labels(self):
        title_text = (
            self.title
            if self.title is not None
            else (self.preset.title or {}).get("text")
        )
        self.title_report = {"visible": False}
        if (self.preset.title or {}).get("visible", True) and title_text:
            rect = api.title_rect(self.preset)
            api._add_label(
                self.layout,
                str(title_text),
                rect,
                self.preset.font("title_pt", 14.0),
                align=str((self.preset.title or {}).get("align") or "center"),
                bold=True,
                role="title",
            )
            self.title_report = {
                "visible": True,
                "text": str(title_text),
                "rect_mm": rect,
            }

        self.subtitle_report = {"visible": False}
        if (self.preset.subtitle or {}).get("visible") and self.subtitle:
            top = float(self.preset.margins_mm.get("top", 5))
            title_height = float((self.preset.title or {}).get("height_mm", 12))
            rect = {
                "x_mm": float(self.preset.margins_mm.get("left", 5)),
                "y_mm": top + title_height,
                "width_mm": self.preset.width_mm
                - float(self.preset.margins_mm.get("left", 5))
                - float(self.preset.margins_mm.get("right", 5)),
                "height_mm": float((self.preset.subtitle or {}).get("height_mm", 8)),
            }
            api._add_label(
                self.layout,
                str(self.subtitle),
                rect,
                self.preset.font("subtitle_pt", 9.0),
                align=str((self.preset.subtitle or {}).get("align") or "center"),
                color="#444444",
                role="subtitle",
            )
            self.subtitle_report = {
                "visible": True,
                "text": str(self.subtitle),
                "rect_mm": rect,
            }

        self.footer_report = {"visible": False}
        if (self.preset.footer or {}).get("visible") and self.footer:
            rect = api.footer_rect(self.preset)
            api._add_label(
                self.layout,
                str(self.footer),
                rect,
                self.preset.font("scale_bar_pt", 7.0),
                align=str((self.preset.footer or {}).get("align") or "right"),
                color="#555555",
                role="footer",
            )
            self.footer_report = {
                "visible": True,
                "text": str(self.footer),
                "rect_mm": rect,
            }

    def _locator(self):
        self.inset_avoidance: dict[str, Any] | None = None
        if "locator" in self.preset.map:
            primary_report = self.map_reports[0]
            primary_rect = self.map_rects[0]
            occupied_corners = set()
            for key in ("north_arrow", "scale_bar", "panel_label", "legend"):
                item_info = primary_report.get(key)
                if (
                    isinstance(item_info, Mapping)
                    and item_info.get("placement") != "below"
                ):
                    corner = api._item_corner_in_rect(item_info, primary_rect)
                    if corner:
                        occupied_corners.add(corner)
            corner_order = api.rank_locator_corners(occupied_corners=occupied_corners)
            locator_report = api.add_locator(
                self.layout,
                self.layers,
                self.map_items[0],
                primary_rect,
                self.masks[0],
                self.preset.map["locator"],
                corner_order=corner_order,
            )
            primary_report["locator"] = locator_report
            self.inset_avoidance = {
                "enabled": True,
                "occupied_corners": sorted(occupied_corners),
                "corner_order": corner_order,
                "locator_visible": bool(locator_report.get("visible")),
                "locator_corner": locator_report.get("corner"),
            }
        if self.leader_obstacles is not None:
            api._add_detail_leaders(
                self.layout, self.map_reports, self.detail_colors, self.leader_obstacles
            )

    def _report(self):
        self.adjustments.extend(api.cartography_review.prepare_layout(self.layout))
        bounds = api._layout_item_bounds(self.layout, self.preset)
        adaptive_report: dict[str, Any] | None = None
        if isinstance(self.adaptive_plan, Mapping):
            adaptive_report = dict(self.adaptive_plan)
            if self.trial_inset:
                # Keep the original side plan for consumers comparing planned vs
                # rendered geometry. The legend report carries the actual bounds.
                adaptive_report["legend_plan"] = {
                    **adaptive_report["legend_plan"], "actual_placement": "inside",
                    "external_only": False, "anchor": self.legend_report["anchor"],
                }
                self.adjustments.append(
                    {
                        "action": "reclaim_legend_column",
                        "anchor": self.legend_report["anchor"],
                    }
                )
            final_occ = api.compute_map_occupancy(
                self.map_rects,
                self.preset.width_mm,
                self.preset.height_mm,
                adaptive_report.get("extent_aspect"),
            )
            adaptive_report["after_occupancy"] = final_occ
            adaptive_report["map_occupancy"] = final_occ["effective_occupancy"]
            adaptive_report["frame_occupancy"] = final_occ["frame_occupancy"]
            adaptive_report["aspect_match_ratio"] = final_occ["aspect_match_ratio"]
            adaptive_report["whitespace_ratio"] = final_occ["whitespace_ratio"]
            adaptive_report["page_orientation"] = (
                "portrait"
                if self.preset.height_mm > self.preset.width_mm
                else "landscape"
            )
            if self.inset_avoidance is not None:
                adaptive_report["inset_avoidance"] = self.inset_avoidance
        if (
            self.legend_report.get("visible")
            and len(self.map_rects) > 1
            and isinstance(self.panel_consistency, Mapping)
        ):
            self.legend_report["shared"] = bool(
                self.panel_consistency.get("shared_legend")
            )
        report = {
            "layout_name": self.layout_name,
            "preset": self.preset.name,
            "page": {
                "width_mm": self.preset.width_mm,
                "height_mm": self.preset.height_mm,
                "orientation": (
                    "portrait"
                    if self.preset.height_mm > self.preset.width_mm
                    else "landscape"
                )
                if self.preset.map.get("automatic")
                else self.preset.page.get("orientation"),
            },
            "dpi": self.preset.dpi,
            "maps": self.map_reports,
            "adjustments": self.adjustments,
            "map_statistics": self.summary,
            "title": self.title_report,
            "subtitle": self.subtitle_report,
            "legend": self.legend_report,
            "footer": self.footer_report,
            "panel_labels": self.panel_reports,
            "items": bounds,
            "all_items_within_page": all(item["within_page"] for item in bounds),
            "font_family": api._legend_font_family(),
        }
        if adaptive_report is not None:
            report["adaptive_layout"] = adaptive_report
        if isinstance(self.panel_consistency, Mapping):
            report["panel_consistency"] = {
                k: v
                for k, v in self.panel_consistency.items()
                if k != "shared_label_overrides"
            }
        return self.layout, report
