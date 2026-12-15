"""Pure-Python unit tests for style_prediction and auto_map profile routing."""

from __future__ import annotations

import pytest

from gismap_mcp import preferences as pref
from gismap_mcp.qgis_worker import auto_map
from gismap_mcp.qgis_worker.layout import LayoutError
from gismap_mcp.qgis_worker.style_prediction import predict_styles
from gismap_mcp.qgis_worker.styling_validation import validate_style_spec
from gismap_mcp.utils.presets import load_presets


def _field(
    name: str,
    role: str,
    *,
    numeric: bool = True,
    eligible: bool = True,
    fmin: float | None = 0.0,
    fmax: float | None = 100.0,
    distinct: int = 12,
    null_count: int = 0,
    unit: str | None = None,
) -> dict:
    return {
        "name": name,
        "role": role,
        "numeric": numeric,
        "eligible": eligible,
        "min": fmin,
        "max": fmax,
        "distinct": distinct,
        "null_count": null_count,
        "unit": unit,
        "reasons": [f"role={role}"],
        "warnings": [],
    }


def _profile(fields: list[dict], *, feature_count: int = 20) -> dict:
    return {
        "scan": "full",
        "rows_scanned": feature_count,
        "feature_count": feature_count,
        "fields": fields,
    }


def _mock_vector(path: str, profile: dict, geom: str = "polygon") -> dict:
    return {
        "kind": "vector",
        "crs": "EPSG:32649",
        "metres": True,
        "stem": path,
        "role": None,
        "geometry": geom,
        "count": profile["feature_count"],
        "numeric": [f["name"] for f in profile["fields"] if f.get("numeric")],
        "strings": [f["name"] for f in profile["fields"] if not f.get("numeric")],
        "profile": profile,
    }


def _validate_all_styles(result: dict) -> None:
    library = load_presets()
    assert isinstance(result["recommended_fields"], list)
    assert isinstance(result["ignored_fields"], list)
    assert isinstance(result["warnings"], list)
    assert isinstance(result["styles"], list) and result["styles"]
    for rec in result["recommended_fields"]:
        assert {"field", "role", "confidence", "why"} <= rec.keys()
        assert 0.0 <= rec["confidence"] <= 1.0
        assert isinstance(rec["why"], str) and rec["why"].strip()
    for ign in result["ignored_fields"]:
        assert {"field", "reason"} <= ign.keys()
        assert isinstance(ign["reason"], str) and ign["reason"].strip()
    for item in result["styles"]:
        assert {"style", "why", "confidence"} <= item.keys()
        assert 0.0 <= item["confidence"] <= 1.0
        assert isinstance(item["why"], str) and item["why"].strip()
        validate_style_spec(
            item["style"], library=library, allow_auto_palette=False
        )


def test_hard_exclusions_and_error_and_total_warnings():
    prof = _profile(
        [
            _field("fid", "identifier", fmin=1, fmax=20, distinct=20),
            _field(
                "adcode",
                "code",
                numeric=False,
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=20,
            ),
            _field("const_v", "constant", fmin=1, fmax=1, distinct=1),
            _field(
                "empty_col",
                "empty",
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=0,
                null_count=20,
            ),
            _field("seq_id", "sequence", fmin=1, fmax=20, distinct=20),
            _field(
                "pop_str",
                "numeric_text",
                numeric=False,
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=20,
            ),
            _field("rmse", "error", fmin=0.01, fmax=0.25, distinct=18),
            _field(
                "shape_area",
                "geographic_measure",
                fmin=1e4,
                fmax=5e5,
                distinct=20,
                unit="m²",
            ),
            _field("pop_total", "total", fmin=1000, fmax=50000, distinct=20, unit="人"),
            _field(
                "pop_density",
                "density",
                fmin=50,
                fmax=1200,
                distinct=20,
                unit="人/km²",
            ),
        ]
    )
    res = predict_styles(prof, "polygon")
    _validate_all_styles(res)

    ignored_names = {x["field"] for x in res["ignored_fields"]}
    assert {
        "fid",
        "adcode",
        "const_v",
        "empty_col",
        "seq_id",
        "pop_str",
        "rmse",
        "shape_area",
        "pop_total",
    } <= ignored_names
    assert [r["field"] for r in res["recommended_fields"]] == ["pop_density"]
    assert res["styles"][0]["style"]["renderer"] == "graduated"
    assert res["styles"][0]["style"]["field"] == "pop_density"
    assert res["styles"][0]["style"]["semantics"] == "sequential"
    joined_warnings = "\n".join(res["warnings"])
    assert "静默强转" in joined_warnings
    assert "误差" in joined_warnings
    assert "归一化" in joined_warnings


def test_change_diverging_center_0_and_ratio_center_1_vs_share():
    prof = _profile(
        [
            _field("gdp_growth", "change", fmin=-4.5, fmax=9.2, distinct=20, unit="%"),
            _field("lq_ratio", "ratio", fmin=0.45, fmax=2.1, distinct=20),
            _field("forest_share", "ratio", fmin=0.08, fmax=0.82, distinct=20),
            _field("urban_pct", "ratio", fmin=5.0, fmax=85.0, distinct=20, unit="%"),
        ]
    )
    res = predict_styles(prof, "polygon")
    _validate_all_styles(res)
    by_field = {s["field"]: s["style"] for s in res["styles"] if "field" in s}

    assert by_field["gdp_growth"]["semantics"] == "diverging"
    assert by_field["gdp_growth"]["center"] == 0
    assert by_field["gdp_growth"]["palette"] == "crameri_vik"

    assert by_field["lq_ratio"]["semantics"] == "ratio"
    assert by_field["lq_ratio"]["center"] == 1
    assert by_field["lq_ratio"]["palette"] == "crameri_vik"

    assert by_field["forest_share"]["semantics"] == "sequential"
    assert "center" not in by_field["forest_share"]

    assert by_field["urban_pct"]["semantics"] == "sequential"
    assert "center" not in by_field["urban_pct"]


def test_bivariate_categorized_ranked_and_zh_number_format():
    prof = _profile(
        [
            _field(
                "pop_density",
                "density",
                fmin=120,
                fmax=25000,
                distinct=20,
                unit="人/km²",
            ),
            _field("gdp_growth", "change", fmin=-3.0, fmax=8.5, distinct=20, unit="%"),
            _field(
                "land_type",
                "category",
                numeric=False,
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=5,
            ),
        ]
    )
    res = predict_styles(prof, "polygon", request="双变量协同关系")
    _validate_all_styles(res)
    assert res["styles"][0]["style"] == {
        "renderer": "bivariate",
        "fields": ["pop_density", "gdp_growth"],
    }
    grads = [s["style"] for s in res["styles"] if s["style"]["renderer"] == "graduated"]
    density_style = next(s for s in grads if s["field"] == "pop_density")
    assert density_style["number_format"] == "zh"
    cats = [
        s["style"] for s in res["styles"] if s["style"]["renderer"] == "categorized"
    ]
    assert cats[0]["palette"] == "okabe_ito"

    ranked_prof = _profile(
        [
            _field("rice_ha", "continuous", fmin=10, fmax=200, distinct=20, unit="ha"),
            _field("wheat_ha", "continuous", fmin=5, fmax=150, distinct=20, unit="ha"),
            _field("corn_ha", "continuous", fmin=8, fmax=180, distinct=20, unit="ha"),
            _field("total_ha", "total", fmin=30, fmax=500, distinct=20, unit="ha"),
        ]
    )
    ranked_res = predict_styles(ranked_prof, "polygon", request="构成")
    _validate_all_styles(ranked_res)
    assert ranked_res["ranked_group"] == {
        "unit": "ha",
        "components": ["rice_ha", "wheat_ha", "corn_ha"],
        "total_field": "total_ha",
        "requested": True,
    }


def test_point_line_heatmap_and_hotspot_distinction():
    pt_prof = _profile(
        [
            _field("station_id", "identifier", fmin=1, fmax=30, distinct=30),
            _field("pm25", "density", fmin=12.0, fmax=95.0, distinct=28, unit="ug/m3"),
            _field(
                "station_type",
                "category",
                numeric=False,
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=4,
            ),
        ],
        feature_count=30,
    )
    pt_res = predict_styles(pt_prof, "Point", request="热力")
    _validate_all_styles(pt_res)
    renderers = [s["style"]["renderer"] for s in pt_res["styles"]]
    assert "heatmap" in renderers
    assert "bivariate" not in renderers
    assert pt_res["styles"][0]["style"]["renderer"] == "heatmap"
    assert pt_res["styles"][0]["style"]["weight_field"] == "pm25"

    unweighted_pt = _profile(
        [_field("station_id", "identifier", fmin=1, fmax=30, distinct=30)],
        feature_count=30,
    )
    hotspot_res = predict_styles(unweighted_pt, "point", request="热点统计")
    _validate_all_styles(hotspot_res)
    assert all(s["style"]["renderer"] != "heatmap" for s in hotspot_res["styles"])
    assert any("热点统计" in w for w in hotspot_res["warnings"])

    unweighted_hm = predict_styles(unweighted_pt, "point", request="热力图")
    _validate_all_styles(unweighted_hm)
    hm_entry = next(
        s for s in unweighted_hm["styles"] if s["style"]["renderer"] == "heatmap"
    )
    assert hm_entry["confidence"] < 0.76
    assert any("无权重热力图" in w for w in unweighted_hm["warnings"])

    line_prof = _profile(
        [
            _field("road_id", "identifier", fmin=1, fmax=15, distinct=15),
            _field("traffic_density", "density", fmin=100, fmax=4500, distinct=15),
        ],
        feature_count=15,
    )
    line_res = predict_styles(line_prof, "Line")
    _validate_all_styles(line_res)
    assert line_res["styles"][0]["style"]["renderer"] == "graduated"
    assert line_res["styles"][0]["style"]["width"] == 0.9

    empty_line_res = predict_styles(
        _profile([_field("road_id", "identifier")]), "line"
    )
    _validate_all_styles(empty_line_res)
    assert empty_line_res["styles"][0]["style"]["renderer"] == "single"
    assert "casing_mm" in empty_line_res["styles"][0]["style"]

    with pytest.raises(ValueError):
        predict_styles(pt_prof, "raster")


def test_auto_map_profile_decision_ambiguity_and_boundary_skip(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))

    multi_profile = _profile(
        [
            _field("fid", "identifier", fmin=1, fmax=20, distinct=20),
            _field("const_v", "constant", fmin=1, fmax=1, distinct=1),
            _field("pop_total", "total", fmin=1000, fmax=50000, distinct=20, unit="人"),
            _field(
                "pop_density",
                "density",
                fmin=50,
                fmax=1200,
                distinct=20,
                unit="人/km²",
            ),
            _field("gdp_growth", "change", fmin=-4.0, fmax=8.0, distinct=20, unit="%"),
        ]
    )
    preferred_only = _profile(
        [
            _field("fid", "identifier", fmin=1, fmax=20, distinct=20),
            _field("const_v", "constant", fmin=1, fmax=1, distinct=1),
            _field("pop_total", "total", fmin=1000, fmax=50000, distinct=20, unit="人"),
            _field(
                "pop_density",
                "density",
                fmin=50,
                fmax=1200,
                distinct=20,
                unit="人/km²",
            ),
        ]
    )
    generic_ambig = _profile(
        [
            _field("a", "continuous", fmin=0, fmax=3, distinct=4),
            _field("b", "constant", fmin=2, fmax=2, distinct=1),
            _field("c", "constant", fmin=3, fmax=3, distinct=1),
        ],
        feature_count=4,
    )
    boundary = {
        "kind": "vector",
        "crs": "EPSG:32649",
        "metres": True,
        "stem": "boundary",
        "role": "boundary",
        "geometry": "polygon",
        "count": 50,
        "numeric": [],
        "strings": [],
    }
    mock_map = {
        "multi": _mock_vector("multi", multi_profile),
        "pref": _mock_vector("pref", preferred_only),
        "generic": _mock_vector("generic", generic_ambig),
        "boundary": boundary,
    }
    monkeypatch.setattr(
        auto_map, "inspect", lambda s, details: dict(mock_map[s["path"]])
    )

    def make_job(layers, **opts):
        return {
            "layers": layers,
            "auto_recipe": {"plan_only": True, **opts},
            "project_path": "out.qgz",
        }

    with pytest.raises(LayoutError) as exc_ambig:
        auto_map.resolve(
            make_job([{"path": "multi"}, {"path": "boundary", "role": "boundary"}])
        )
    assert exc_ambig.value.code == "MAP_INPUT_REQUIRED"
    assert len(exc_ambig.value.details["candidates"]) >= 2
    assert exc_ambig.value.details["reasons"]

    with pytest.raises(LayoutError) as exc_gen:
        auto_map.resolve(make_job([{"path": "generic"}]))
    assert exc_gen.value.code == "MAP_INPUT_REQUIRED"

    job, match, dry = auto_map.resolve(
        make_job([{"path": "pref"}, {"path": "boundary", "role": "boundary"}])
    )
    assert dry and match["workflow"] == "choropleth"
    assert match["style"] == job["layers"][1]["style"]
    assert match["style"]["field"] == "pop_density"
    assert any("pop_density" in r for r in match["reasons"])
    assert match["ignored_field_count"] == len(match["ignored_fields"])

    job_div, match_div, _ = auto_map.resolve(
        make_job([{"path": "multi"}], request="GDP增长率发散")
    )
    assert match_div["workflow"] == "choropleth"
    assert match_div["style"] == job_div["layers"][0]["style"]
    assert match_div["style"]["semantics"] == "diverging"
    assert match_div["style"]["center"] == 0

    job_biv, match_biv, _ = auto_map.resolve(
        make_job([{"path": "multi"}], request="双变量协同")
    )
    assert match_biv["workflow"] == "bivariate"
    assert match_biv["style"] == job_biv["layers"][0]["style"]
    assert match_biv["style"] == {
        "renderer": "bivariate",
        "fields": ["pop_density", "gdp_growth"],
    }


def test_explicit_opts_preferences_validation_and_strict_guards(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))

    poly_share = _profile(
        [
            _field("pop_density", "density", fmin=50, fmax=1200, distinct=20),
            _field(
                "forest_share", "ratio", fmin=0.05, fmax=0.85, distinct=20, unit="%"
            ),
            _field("gdp_growth", "change", fmin=-3.0, fmax=9.0, distinct=20, unit="%"),
        ]
    )
    single_poly = _profile(
        [_field("pop_density", "density", fmin=50, fmax=1200, distinct=20)]
    )
    unweighted_pts = _profile(
        [_field("station_id", "identifier", fmin=1, fmax=30, distinct=30)],
        feature_count=30,
    )
    many_ignored = _profile(
        [_field(f"id_{i}", "identifier", fmin=1, fmax=20) for i in range(12)]
        + [_field(f"err_{i}", "error", fmin=0.1, fmax=0.9) for i in range(8)]
    )

    mock_map = {
        "poly_share": _mock_vector("poly_share", poly_share),
        "single_poly": _mock_vector("single_poly", single_poly),
        "pts": _mock_vector("pts", unweighted_pts, geom="point"),
        "many": _mock_vector("many", many_ignored),
    }
    monkeypatch.setattr(
        auto_map, "inspect", lambda s, details: dict(mock_map[s["path"]])
    )

    def make_job(path, plan_only=True, **opts):
        return {
            "layers": [{"path": path}],
            "auto_recipe": {"plan_only": plan_only, **opts},
            "project_path": "out.qgz",
        }

    # 1. Explicit opts override predicted defaults and stay synced with match.style
    job, match, _ = auto_map.resolve(
        make_job(
            "single_poly",
            palette="viridis",
            count=6,
            mode="quantile",
            number_format="zh",
        )
    )
    assert match["style"] == job["layers"][0]["style"]
    assert match["style"]["palette"] == "viridis"
    assert match["style"]["classes"] == 6
    assert match["style"]["mode"] == "quantile"
    assert match["style"]["number_format"] == "zh"

    # 2. Learned/pinned preferences apply when palette is not explicit
    pref.change("choropleth", "set", {"palette": "brewer_ylgnbu"})
    job_pref, match_pref, _ = auto_map.resolve(make_job("single_poly"))
    assert match_pref["style"] == job_pref["layers"][0]["style"]
    assert match_pref["style"]["palette"] == "brewer_ylgnbu"

    # 3. Misspelled / invalid options fail in both plan_only and full resolve
    for dry_flag in (True, False):
        with pytest.raises(ValueError):
            auto_map.resolve(make_job("single_poly", plan_only=dry_flag, typo=True))
        with pytest.raises(LayoutError) as exc_conflict:
            auto_map.resolve(
                make_job(
                    "poly_share",
                    plan_only=dry_flag,
                    request="GDP增长率发散",
                    palette="viridis",
                )
            )
        assert exc_conflict.value.code == "PALETTE_SEMANTIC_CONFLICT"

    # 4. Explicit bivariate / heatmap with unsupported inputs must NOT fall back
    with pytest.raises(LayoutError) as exc_biv:
        auto_map.resolve(make_job("single_poly", request="双变量协同"))
    assert exc_biv.value.code == "MAP_INPUT_REQUIRED"

    with pytest.raises(LayoutError) as exc_hm_poly:
        auto_map.resolve(make_job("single_poly", request="热力图"))
    assert exc_hm_poly.value.code == "MAP_INPUT_REQUIRED"

    with pytest.raises(LayoutError) as exc_hm_pts:
        auto_map.resolve(make_job("pts", request="热力图"))
    assert exc_hm_pts.value.code == "MAP_INPUT_REQUIRED"

    with pytest.raises(LayoutError) as exc_hotspot:
        auto_map.resolve(make_job("pts", request="热点统计"))
    assert exc_hotspot.value.code == "MAP_INPUT_REQUIRED"

    # 5. Vector share request must NOT misroute to raster statistics
    job_share, match_share, _ = auto_map.resolve(
        make_job("poly_share", request="森林占比设色")
    )
    assert match_share["workflow"] == "choropleth"
    assert match_share["style"]["field"] == "forest_share"
    assert match_share["style"]["semantics"] == "sequential"
    assert "center" not in match_share["style"]
    assert match_share["style"] == job_share["layers"][0]["style"]

    # 6. Bounded ignored_fields and warnings with total counts
    with pytest.raises(LayoutError) as exc_many:
        auto_map.resolve(make_job("many"))
    details = exc_many.value.details
    assert len(details["ignored_fields"]) == 8
    assert details["ignored_field_count"] == 20
    assert len(details["warnings"]) == 6
    assert details["warning_count"] == 8


def test_boundary_layer_index_and_explicit_field_intent_conflicts(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))

    single_poly = _profile(
        [_field("pop_density", "density", fmin=50, fmax=1200, distinct=20)]
    )
    multi_poly = _profile(
        [
            _field("pop_density", "density", fmin=50, fmax=1200, distinct=20),
            _field("gdp_growth", "change", fmin=-3.0, fmax=8.0, distinct=20),
        ]
    )
    pt_prof = _profile(
        [
            _field("pm25", "density", fmin=10.0, fmax=90.0, distinct=20),
            _field(
                "st_type",
                "category",
                numeric=False,
                eligible=False,
                fmin=None,
                fmax=None,
                distinct=4,
            ),
        ],
        feature_count=20,
    )
    outline_default = {
        "kind": "vector",
        "crs": "EPSG:32649",
        "metres": True,
        "stem": "outline",
        "role": None,
        "geometry": "polygon",
        "count": 1,
        "numeric": [],
        "strings": [],
    }
    bg_raster = {
        "kind": "raster",
        "crs": "EPSG:32649",
        "metres": True,
        "stem": "hillshade",
        "role": "background",
    }
    mock_map = {
        "single_poly": _mock_vector("single_poly", single_poly),
        "multi_poly": _mock_vector("multi_poly", multi_poly),
        "pts": _mock_vector("pts", pt_prof, geom="point"),
        "outline": outline_default,
        "bg": bg_raster,
    }
    monkeypatch.setattr(
        auto_map, "inspect", lambda s, details: dict(mock_map[s["path"]])
    )

    def make_job(layers, **opts):
        return {
            "layers": layers,
            "auto_recipe": {
                "plan_only": True,
                "approved": False,
                "memory": False,
                **opts,
            },
            "project_path": "out.qgz",
        }

    # 1. Untagged count=1 outline defaults to boundary in recipes._builtin:
    # thematic layer must be at index 1 (no KeyError: 'palette' on boundary!)
    job_out, match_out, _ = auto_map.resolve(
        make_job([{"path": "single_poly"}, {"path": "outline"}], field="pop_density")
    )
    assert job_out["layers"][0]["path"] == "outline"
    assert job_out["layers"][0]["style"]["renderer"] == "single"
    assert job_out["layers"][1]["path"] == "single_poly"
    assert job_out["layers"][1]["style"] == match_out["style"]

    # 2. Same with non-graduated (bivariate) + untagged outline + background raster
    job_biv, match_biv, _ = auto_map.resolve(
        make_job(
            [
                {"path": "multi_poly"},
                {"path": "outline"},
                {"path": "bg", "role": "background"},
            ],
            field="pop_density",
            request="双变量",
        )
    )
    assert job_biv["layers"][0]["path"] == "outline"
    assert job_biv["layers"][0]["style"]["renderer"] == "single"
    assert job_biv["layers"][1]["path"] == "multi_poly"
    assert job_biv["layers"][1]["style"] == {
        "renderer": "bivariate",
        "fields": ["pop_density", "gdp_growth"],
    }
    assert match_biv["style"] == job_biv["layers"][1]["style"]
    assert job_biv["layers"][2]["path"] == "bg"

    # 3. Explicit field + heatmap/bivariate conflicts must raise MAP_INPUT_REQUIRED
    with pytest.raises(LayoutError) as exc_hm:
        auto_map.resolve(
            make_job([{"path": "single_poly"}], field="pop_density", request="heatmap")
        )
    assert exc_hm.value.code == "MAP_INPUT_REQUIRED"

    with pytest.raises(LayoutError) as exc_biv:
        auto_map.resolve(
            make_job(
                [{"path": "single_poly"}], field="pop_density", request="bivariate"
            )
        )
    assert exc_biv.value.code == "MAP_INPUT_REQUIRED"

    with pytest.raises(LayoutError) as exc_cat_hm:
        auto_map.resolve(
            make_job([{"path": "pts"}], field="st_type", request="heatmap")
        )
    assert exc_cat_hm.value.code == "MAP_INPUT_REQUIRED"

    # 4. Compatible explicit field + heatmap on point -> weighted heatmap
    job_pt_hm, match_pt_hm, _ = auto_map.resolve(
        make_job([{"path": "pts"}], field="pm25", request="heatmap")
    )
    assert match_pt_hm["workflow"] == "heatmap"
    assert match_pt_hm["style"]["renderer"] == "heatmap"
    assert match_pt_hm["style"]["weight_field"] == "pm25"
    assert match_pt_hm["style"] == job_pt_hm["layers"][0]["style"]
