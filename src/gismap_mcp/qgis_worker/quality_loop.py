"""Opt-in, deterministic layout search using rendered QGIS output."""

import json
import shutil
from pathlib import Path
from uuid import uuid4

from gismap_mcp.utils.presets import load_presets

from .layout import LayoutError, _canonical, _layer_path, export_map, safe_filename
from .layout import _auto_preset_name as _auto_preset_name
from .quality_assessment import (
    MAX_REVIEW85_REPAIRS,
    _curated_alternative,
    _repair,
    _repair_actions as _repair_actions,
    _review85_item_kind as _review85_item_kind,
    _wrap_title_text as _wrap_title_text,
    assessment,
    check_regression_guard,
    has_review85_defects,
    propose_review85_repair,
    review85_summary as review85_summary,
)
from .quality_options import _context as _context
from .quality_options import _continuous as _continuous
from .quality_options import (
    _invalid,
    _revise_layers,
    locked_options,
    plan,
)
from .quality_options import adjust as adjust
from .quality_report import review_page
from .render_plan import can_curated_have_alternative, candidate_signature

def rank(rows):
    for row in rows:
        row["score"] = None
        row.pop("regression_guard_failed", None)
    eligible = [row for row in rows if row["export_ok"]]
    if not eligible:
        raise LayoutError(
            "No candidate passed export checks",
            code="NO_VALID_LAYOUT",
            details={"candidates": rows},
        )
    best_count = max(row["labels"] for row in eligible)
    for row in eligible:
        row["penalties"]["lost_labels"] = round(
            20 * (best_count - row["labels"]) / max(1, best_count), 2
        )
        row["score"] = round(max(0, 100 - sum(row["penalties"].values())), 2)
    baseline = next(
        (
            row
            for row in eligible
            if (row.get("variant") or {}).get("name") == "baseline"
        ),
        None,
    )
    contenders = []
    for row in eligible:
        variant = row.get("variant") or {}
        if (
            baseline is not None
            and row is not baseline
            and (variant.get("review85") or variant.get("name") == "repair")
        ):
            regressions = check_regression_guard(row, baseline)
            if regressions:
                row["regression_guard_failed"] = regressions
                continue
        contenders.append(row)
    pool = contenders or eligible
    return max(
        pool,
        key=lambda row: (
            not row["warnings"],
            not has_review85_defects(row),
            row["score"],
        ),
    )


def run(params, create):
    from .render_budget import execute
    decision = plan(params)
    return execute(params, lambda: _render(params, create, decision))


class _RenderSearch:
    """Candidate and export state for one quality search."""

    def __init__(self, params, create, decision):
        from .visual_review import suggest

        self.params = params
        self.create = create
        self.decision = decision
        self.mode = self.params["quality_loop"].get("mode", "publication")
        self._prepare_project()
        self.library = load_presets()
        self.rows = []
        self.skipped = []
        self.seen_signatures = {}

        # OGR may keep GeoPackages open after project.clear() on Windows. Keep the
        # candidates editable and separate from the selected project's dependencies.
        self.preview_dir = (
            self.target.parent / (self.target.stem + "_candidates") / uuid4().hex[:10]
        )
        self.requested = self.decision["visual_feedback"]
        if self.ranked and self.requested:
            _invalid("ranked uses fixed map furniture")
        self.direct_fast = self.ranked or (self.mode == "fast" and not self.requested)
        curated_can_alt, self.curated_alt_skip = (
            can_curated_have_alternative(self.decision, self.base, library=self.library)
            if self.curated and not self.ranked
            else (False, None)
        )
        self.curated_direct = self.curated and not self.ranked and not curated_can_alt
        self.preferences = (
            self.requested
            if self.curated
            else (suggest({}, self.requested) if self.requested else None)
        )
        self.locked = locked_options(self.params, self.decision)
        self.original_title = self.base.get("title")
        self.actual_preview_count = 0
        self.review85_attempts = 0
        self.final_regression_rejected = []
        self.final = None
        self.exported = None
        self.checked = None

    def _prepare_project(self):
        path = self.params.get("project_path") or self.params.get("output_path")
        if not path:
            _invalid("quality_loop needs project_path")
        self.target = Path(path).expanduser().resolve().with_suffix(".qgz")
        inputs = {_canonical(_layer_path(x)[0]) for x in self.params["layers"]}
        outputs = [
            self.target.with_suffix(ext)
            for ext in (".qgz", ".qpt", ".quality.json", ".quality.html")
        ]
        outputs += [
            self.target.parent / (safe_filename(self.target.stem) + ext)
            for ext in (".png", ".pdf")
        ]
        if any(_canonical(p) in inputs for p in outputs):
            _invalid("Quality loop output overlaps an input")
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.base = {
            **self.params,
            "preset": self.decision["preset"],
            "project_path": str(self.target),
        }
        self.base.pop("quality_loop")
        if self.params["quality_loop"].get("reference_layout"):
            self.base["_reference_layout"] = self.params["quality_loop"][
                "reference_layout"
            ]
        if "print_width_mm" in self.params["quality_loop"]:
            self.base["_print_width"] = self.params["quality_loop"]["print_width_mm"]
        elif self.decision["column"] == "single" and (
            str(self.decision["preset"]).startswith("journal_series_")
            or self.params.get("map_statistics") is not None
        ):
            self.base["_print_width"] = 89
        self.curated = self.mode == "curated"
        self.preview_dpi = min(self.decision["dpi"], 150) if self.curated else 180
        if self.params["quality_loop"].get("paper_style"):
            self.base["_paper_style"] = True
        if self.params["quality_loop"].get("design"):
            self.base["_design"] = {
                **self.base.get("_design", {}),
                **self.params["quality_loop"]["design"],
            }
            self.base["layers"] = _revise_layers(
                self.base["layers"], self.base["_design"]
            )
        self.ranked = (
            isinstance(self.base.get("map_statistics"), dict)
            and "ranked" in self.base["map_statistics"]
        )
        if not self.ranked:
            self.base["_adaptive_layout"] = True
        if (
            self.curated
            and self.decision["purpose"] in ("regional", "statistics", "terrain")
            and not self.ranked
        ):
            self.base["_adaptive_furniture"] = True
            self.base["_design"] = {
                **self.base.get("_design", {}),
                **self.decision["visual_feedback"],
            }
        self.trial_layers = [
            {k: v for k, v in x.items() if k != "style_path"}
            if isinstance(x, dict)
            else x
            for x in self.base["layers"]
        ]

    def record_skip(self, name, reason, *, equivalent_to=None):
        entry = {"name": name, "reason": reason}
        if equivalent_to:
            entry["equivalent_to"] = equivalent_to
        self.skipped.append(entry)

    def _current_best_row(self):
        eligible_rows = [r for r in self.rows if r.get("export_ok")]
        if not eligible_rows:
            return self.rows[0] if self.rows else None
        base_row = next(
            (
                r
                for r in eligible_rows
                if (r.get("variant") or {}).get("name") == "baseline"
            ),
            None,
        )
        pool = [
            r
            for r in eligible_rows
            if base_row is None
            or r is base_row
            or not check_regression_guard(r, base_row)
        ] or eligible_rows
        return max(
            pool,
            key=lambda r: (
                not r.get("warnings"),
                not has_review85_defects(r),
                float((r.get("layout_review") or {}).get("score", 0.0)),
                r.get("labels") or 0,
            ),
        )

    def _review85_improved(self, cand, ref):
        c_lr = cand.get("layout_review") or {}
        r_lr = ref.get("layout_review") or {}
        if not (c_lr.get("available") and r_lr.get("available")):
            return False
        return (
            int(c_lr.get("collision_count", 0)) < int(r_lr.get("collision_count", 0))
            or len(c_lr.get("overflow") or []) < len(r_lr.get("overflow") or [])
            or int(c_lr.get("missing_labels", 0)) < int(r_lr.get("missing_labels", 0))
            or float(c_lr.get("score", 0.0)) > float(r_lr.get("score", 0.0))
        )

    def _trial(self, name, variant, *, review=False):
        options = dict(
            self.base,
            layers=self.trial_layers,
            project_path=str(self.preview_dir / f"{name}.qgz"),
            export=dict(
                formats=["png"],
                dpi=self.preview_dpi,
                output_dir=str(self.preview_dir),
                filename=name,
            ),
        )
        if "wrap" in variant:
            options["title"] = variant["wrap"]
        if review:
            self.review85_attempts += 1
        self.actual_preview_count += 1
        try:
            trial = self.create(options, None if name == "baseline" else variant)
        except LayoutError as exc:
            if not exc.code.startswith("EXPORT_"):
                raise
            self.rows.append(
                dict(
                    variant=variant,
                    warnings={exc.code: 1},
                    export_ok=False,
                    penalties={},
                    error=str(exc),
                )
            )
            return None
        return trial

    def _run_review85_repairs(self, *, preserve_direct_baseline=False):
        from .visual_review import inspect_print, mismatches

        current_best = self._current_best_row()
        if not current_best or not has_review85_defects(current_best):
            return
        baseline_row = next(
            (
                r
                for r in self.rows
                if (r.get("variant") or {}).get("name") == "baseline"
            ),
            None,
        )
        tried_actions = set()
        preserved = False
        for step in range(1, MAX_REVIEW85_REPAIRS + 1):
            if not has_review85_defects(current_best):
                break
            proposal = propose_review85_repair(
                current_best,
                self.base,
                self.locked,
                step=step,
                tried_actions=tried_actions,
            )
            if not proposal:
                self.record_skip(
                    f"review85_fix_{step}",
                    "all_applicable_controls_locked"
                    if self.locked
                    else "no_applicable_review85_repair",
                )
                break
            tried_actions.add(proposal["_action_key"])
            sig = candidate_signature(self.base, variant=proposal, library=self.library)
            if sig in self.seen_signatures:
                self.record_skip(
                    proposal["name"],
                    "equivalent_layout_and_style",
                    equivalent_to=self.seen_signatures[sig],
                )
                continue
            self.seen_signatures[sig] = proposal["name"]
            self.preview_dir.mkdir(parents=True, exist_ok=True)
            if preserve_direct_baseline and not preserved and baseline_row is not None:
                self._preserve_baseline(baseline_row)
                preserved = True
            trial = self._trial(proposal["name"], proposal, review=True)
            if trial is None:
                continue
            row = assessment(trial, trial["export"])
            if (
                self.decision["purpose"] in ("regional", "terrain", "statistics")
                and len(trial["layout"]["maps"]) == 1
                and trial["layout"]["maps"][0]["north_arrow"].get("visible")
            ):
                evidence = inspect_print(trial, trial["export"])
                row["visual"] = evidence
                if self.preferences:
                    missing = mismatches(evidence, self.preferences)
                    row["penalties"]["placement"] = sum(
                        12 if k in self.decision["visual_feedback"] else 3
                        for k in missing
                    )
            candidate_row = {
                **row,
                "variant": proposal,
                "preview": trial["export"]["exports"][0]["path"],
                "project_path": trial["project_path"],
            }
            self.rows.append(candidate_row)
            if candidate_row["export_ok"] and not check_regression_guard(
                candidate_row, baseline_row
            ):
                if not has_review85_defects(candidate_row):
                    current_best = candidate_row
                    break
                if self._review85_improved(candidate_row, current_best):
                    current_best = candidate_row

    def _preserve_baseline(self, baseline_row):
        saved_base_png = self.preview_dir / "baseline.png"
        saved_base_qgz = self.preview_dir / "baseline.qgz"
        if not saved_base_png.exists() and Path(baseline_row["preview"]).is_file():
            shutil.copy2(baseline_row["preview"], saved_base_png)
        if not saved_base_qgz.exists() and Path(baseline_row["project_path"]).is_file():
            shutil.copy2(baseline_row["project_path"], saved_base_qgz)
        if saved_base_png.is_file():
            baseline_row["preview"] = str(saved_base_png)
        if saved_base_qgz.is_file():
            baseline_row["project_path"] = str(saved_base_qgz)

    def _export_final(self, variant):
        from . import turbo

        final = self.create(self.base, variant)
        # Re-open from disk to check that saved layer and layout bindings survived.
        turbo.set_loaded_project_sig(None)
        exported = export_map(dict(
            project_path=str(self.target), layout_name=final["layout_name"],
            output_dir=str(self.target.parent), filename=self.target.stem,
            dpi=self.decision["dpi"], formats=["png", "pdf"],
        ))
        return final, exported, assessment(final, exported)

    def _curated(self):
        self.record_skip("alternative", self.curated_alt_skip or "no_movable_furniture")
        baseline_variant = {"name": "baseline"}
        self.seen_signatures[
            candidate_signature(self.base, variant=None, library=self.library)
        ] = "baseline"
        self.final, self.exported, self.checked = self._export_final(None)
        baseline_row = {
            **self.checked,
            "variant": baseline_variant,
            "preview": self.exported["exports"][0]["path"],
            "project_path": self.final["project_path"],
        }
        self.rows.append(baseline_row)
        repair_variant = _repair(self.rows, self.base.get("title"))
        if repair_variant and self.locked:
            repair_variant = {**repair_variant, "locked": sorted(self.locked)}
        if not repair_variant:
            self.record_skip(
                "repair",
                "no_applicable_repair"
                if self.checked["warnings"]
                else "no_repair_triggers",
            )
        else:
            repair_sig = candidate_signature(
                self.base, variant=repair_variant, library=self.library
            )
            if repair_sig in self.seen_signatures:
                self.record_skip(
                    "repair",
                    "equivalent_layout_and_style",
                    equivalent_to=self.seen_signatures[repair_sig],
                )
            else:
                self.seen_signatures[repair_sig] = "repair"
                self.preview_dir.mkdir(parents=True, exist_ok=True)
                # Preserve baseline artifacts before repair may overwrite target.
                saved_base_png = self.preview_dir / "baseline.png"
                saved_base_qgz = self.preview_dir / "baseline.qgz"
                shutil.copy2(self.exported["exports"][0]["path"], saved_base_png)
                shutil.copy2(self.final["project_path"], saved_base_qgz)
                baseline_row["preview"] = str(saved_base_png)
                baseline_row["project_path"] = str(saved_base_qgz)
                trial = self._trial("repair", repair_variant)
                if trial is not None:
                    row = assessment(trial, trial["export"])
                    self.rows.append({**row, "variant": repair_variant,
                                 "preview": trial["export"]["exports"][0]["path"],
                                 "project_path": trial["project_path"]})
        self._run_review85_repairs(preserve_direct_baseline=True)
        if len(self.rows) > 1:
            self.choice = rank(self.rows)["variant"]
            if self.choice["name"] != "baseline":
                if "wrap" in self.choice:
                    self.base["title"] = self.choice["wrap"]
                final_cand, exported_cand, checked_cand = self._export_final(
                    self.choice
                )
                final_regs = (
                    check_regression_guard(checked_cand, baseline_row)
                    if self.choice.get("review85")
                    else []
                )
                if final_regs:
                    self.final_regression_rejected.append(
                        {"name": self.choice["name"], "reasons": final_regs}
                    )
                    self.choice = baseline_row["variant"]
                    if self.original_title is not None:
                        self.base["title"] = self.original_title
                    else:
                        self.base.pop("title", None)
                    self.final, self.exported, self.checked = self._export_final(None)
                else:
                    self.final, self.exported, self.checked = (
                        final_cand,
                        exported_cand,
                        checked_cand,
                    )
        elif self.checked["export_ok"]:
            rank(self.rows)
        else:
            self.rows[0]["score"] = None

    def _assess_preview(self, trial, name, variant):
        from .visual_review import inspect_print, mismatches, suggest

        row = assessment(trial, trial["export"])
        if (
            self.decision["purpose"] in ("regional", "terrain", "statistics")
            and len(trial["layout"]["maps"]) == 1
            and trial["layout"]["maps"][0]["north_arrow"].get("visible")
        ):
            evidence = inspect_print(trial, trial["export"])
            row["visual"] = evidence
            if not self.curated and name == "baseline" and evidence["available"]:
                proposed = suggest(evidence, self.requested)
                if self.requested or mismatches(evidence, proposed):
                    self.preferences = proposed
            if self.preferences:
                missing = mismatches(evidence, self.preferences)
                row["penalties"]["placement"] = sum(
                    12 if k in self.decision["visual_feedback"] else 3
                    for k in missing
                )
        self.rows.append(
            {
                **row,
                "variant": variant,
                "preview": trial["export"]["exports"][0]["path"],
                "project_path": trial["project_path"],
            }
        )
        return row

    def _previews(self):
        from .visual_review import mismatches

        self.preview_dir.mkdir(parents=True)
        if self.curated:
            sequence = ("baseline", "alternative", "repair")
        elif self.mode == "fast":
            self.record_skip("alternative", "fast_mode_skips_alternative")
            sequence = ("baseline", "repair", "visual")
        else:
            sequence = ("baseline", "alternative", "repair", "visual")
        for idx, name in enumerate(sequence):
            variant = (
                _repair(self.rows, self.base.get("title"))
                if name == "repair"
                else {"name": name}
            )
            if self.curated and name == "alternative":
                variant = _curated_alternative(
                    self.rows[0], self.base.get("_design", {})
                )
                if not variant:
                    has_pos = bool(self.rows[0].get("visual", {}).get("positions"))
                    self.record_skip(
                        "alternative",
                        "furniture_locked_by_design"
                        if has_pos
                        else "no_movable_furniture",
                    )
                    continue
            if name == "repair" and not variant:
                has_warn = any(row.get("warnings") for row in self.rows)
                self.record_skip(
                    "repair",
                    "no_applicable_repair" if has_warn else "no_repair_triggers",
                )
                continue
            if name == "visual":
                if not self.preferences:
                    self.record_skip("visual", "no_visual_preferences")
                    break
                variant["preferences"] = self.preferences
                if self.rows[-1]["variant"].get("wrap"):
                    variant["wrap"] = self.rows[-1]["variant"]["wrap"]
            if not variant:
                continue
            if name in ("alternative", "repair") and self.locked:
                variant = {**variant, "locked": sorted(self.locked)}
            sig = candidate_signature(
                self.base,
                variant=None if name == "baseline" else variant,
                library=self.library,
            )
            if sig in self.seen_signatures:
                self.record_skip(
                    name,
                    "equivalent_layout_and_style",
                    equivalent_to=self.seen_signatures[sig],
                )
                continue
            self.seen_signatures[sig] = name
            trial = self._trial(name, variant)
            if trial is None:
                continue
            row = self._assess_preview(trial, name, variant)
            matched = (
                self.base.get("_design")
                and self.requested
                and row.get("visual", {}).get("available")
                and not mismatches(row["visual"], self.preferences or {})
            )
            if (
                self.mode == "standard"
                and name == "baseline"
                and (not self.preferences or matched)
                and row["export_ok"]
                and not row["warnings"]
                and not row["layout_problems"]
                and not has_review85_defects(row)
                and not trial["export"]["review_required"]
                and not row["penalties"]["font_reduction"]
                and not row["print_quality"]["flags"]
                and row["frame_fraction"] >= 0.6
            ):
                for remaining in sequence[idx + 1:]:
                    self.record_skip(remaining, "standard_early_exit")
                break
        self._run_review85_repairs(preserve_direct_baseline=False)

    def _select(self):
        if self.final is None:
            self.choice = (
                rank(self.rows)["variant"] if self.rows else {"name": "baseline"}
            )
            if "wrap" in self.choice:
                self.base["title"] = self.choice["wrap"]
            self.final, self.exported, self.checked = self._export_final(
                None if self.choice["name"] == "baseline" else self.choice
            )
            baseline_preview = next(
                (
                    r
                    for r in self.rows
                    if (r.get("variant") or {}).get("name") == "baseline"
                ),
                None,
            )
            if self.choice.get("review85") and baseline_preview is not None:
                final_regs = check_regression_guard(self.checked, baseline_preview)
                if final_regs:
                    self.final_regression_rejected.append(
                        {"name": self.choice["name"], "reasons": final_regs}
                    )
                    self.choice = baseline_preview["variant"]
                    if self.original_title is not None:
                        self.base["title"] = self.original_title
                    else:
                        self.base.pop("title", None)
                    self.final, self.exported, self.checked = self._export_final(None)
            if self.direct_fast:
                self.rows.append(
                    {
                        **self.checked,
                        "variant": self.choice,
                        "preview": self.exported["exports"][0]["path"],
                        "project_path": self.final["project_path"],
                    }
                )
                if self.checked["export_ok"]:
                    rank(self.rows)
                else:
                    self.rows[0]["score"] = None
        else:
            if self.final_regression_rejected:
                self.choice = next(
                    (
                        r["variant"]
                        for r in self.rows
                        if (r.get("variant") or {}).get("name") == "baseline"
                    ),
                    self.rows[0]["variant"],
                )
            else:
                self.choice = next(
                    (
                        row["variant"]
                        for row in self.rows
                        if row.get("score") is not None
                    ),
                    self.rows[0]["variant"],
                )
                if len(self.rows) > 1:
                    self.choice = rank(self.rows)["variant"]

    def _auto_review(self):
        baseline_candidate = next(
            (
                r
                for r in self.rows
                if (r.get("variant") or {}).get("name") == "baseline"
            ),
            None,
        )
        base_lr = (
            (baseline_candidate or {}).get("layout_review")
            if baseline_candidate
            else None
        )
        final_lr = self.checked.get("layout_review")
        base_lr_score = (
            base_lr.get("score")
            if isinstance(base_lr, dict) and base_lr.get("available")
            else None
        )
        final_lr_score = (
            final_lr.get("score")
            if isinstance(final_lr, dict) and final_lr.get("available")
            else None
        )
        auto_review = {
            "enabled": not self.direct_fast,
            "max_rounds": MAX_REVIEW85_REPAIRS,
            "attempted_rounds": self.review85_attempts,
            "locked_options": sorted(self.locked),
            "baseline_score": base_lr_score,
            "final_score": final_lr_score,
            "improved": bool(
                base_lr_score is not None
                and final_lr_score is not None
                and final_lr_score > base_lr_score
            ),
            "regression_rejected": [
                {
                    "name": r["variant"]["name"],
                    "reasons": list(r["regression_guard_failed"]),
                }
                for r in self.rows
                if r.get("regression_guard_failed")
            ]
            + self.final_regression_rejected,
        }
        return auto_review

    def _report(self):
        from .visual_review import inspect_print, mismatches

        winner = next(row for row in self.rows if row["variant"] is self.choice)
        if (self.preferences or self.base.get("_adaptive_furniture")) and len(
            self.final["layout"]["maps"]
        ) == 1:
            self.checked["visual"] = inspect_print(self.final, self.exported)
        if self.base.get("_adaptive_furniture"):
            for frame in self.final["layout"]["maps"]:
                for key in ("north_arrow", "scale_bar"):
                    if frame[key].get("placement") in ("preset", "unverified"):
                        self.checked["warnings"][key + "_clearance_unverified"] = 1
        if any(
            frame.get("locator", {}).get("visible") is False
            for frame in self.final["layout"]["maps"]
        ):
            self.checked["warnings"]["locator_clearance_unverified"] = 1
        self.checked["unmet_preferences"] = mismatches(
            self.checked.get("visual", {}), self.requested
        )
        self.checked["lost_labels"] = max(0, winner["labels"] - self.checked["labels"])
        if self.ranked:
            self.checked["lost_labels"] = max(
                0, len(self.final["layout"]["ranked"]["rows"]) - self.checked["labels"]
            )
        self.checked["score"] = round(
            max(0, 100 - sum(self.checked["penalties"].values())), 2
        )
        reasons = {}
        for row in self.rows:
            if row is winner:
                continue
            if not row["export_ok"]:
                cause = "failed_export_checks"
            elif row.get("regression_guard_failed"):
                cause = "regression_guard"
            elif row["warnings"] and not winner["warnings"]:
                cause = "review_warnings"
            elif has_review85_defects(row) and not has_review85_defects(winner):
                cause = "layout_review"
            elif row["score"] == winner["score"]:
                cause = "tie_prefer_earlier"
            else:
                cause = max(
                    row["penalties"],
                    key=lambda k: row["penalties"][k] - winner["penalties"].get(k, 0),
                )
            reasons[row["variant"]["name"]] = cause
        auto_review = self._auto_review()
        report = dict(
            plan=self.decision,
            mode=self.mode,
            preview_dpi=None if self.actual_preview_count == 0 else self.preview_dpi,
            preview_count=self.actual_preview_count,
            candidates=self.rows,
            skipped_candidates=self.skipped,
            selected=self.choice["name"],
            rejected_because=reasons,
            final=self.checked,
            auto_review=auto_review,
            review_required=bool(
                self.exported["review_required"]
                or self.checked["lost_labels"]
                or has_review85_defects(self.checked)
                or any(
                    k.endswith("_clearance_unverified")
                    for k in self.checked["warnings"]
                )
                or self.checked["print_quality"]["flags"]
                or self.checked.get("unmet_preferences")
            ),
        )
        if self.params.get("_preference_scope") and self.exported["ok"]:
            from gismap_mcp.preferences import snapshot

            report["design"] = snapshot(
                self.params, self.final, self.exported, self.checked
            )
            self.final["preferences"] = report["design"]["sources"]
        audit = self.target.with_suffix(".quality.json")
        audit.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
        )
        html = self.target.with_suffix(".quality.html")
        html.write_text(
            review_page(report, self.target, self.params.get("title")), encoding="utf8"
        )
        self.final.update(
            export=self.exported,
            quality_loop=report,
            review_required=report["review_required"],
            ok=self.exported["ok"],
            quality_path=str(audit),
            comparison_path=str(html),
        )
        return self.final

    def run(self):
        if self.direct_fast:
            skip_reason = "ranked_fixed_furniture" if self.ranked else "fast_direct"
            for skip_name in (
                ("alternative", "repair")
                if self.curated
                else ("alternative", "repair", "visual")
            ):
                self.record_skip(skip_name, skip_reason)
        elif self.curated_direct:
            self._curated()
        else:
            self._previews()
        self._select()
        return self._report()



def _render(params, create, decision):
    return _RenderSearch(params, create, decision).run()
