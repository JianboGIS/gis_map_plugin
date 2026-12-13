"""Resolve layer roles for each analysis goal."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker.analysis_parameters import (
    _ROLE_HINTS,
    SUPPORTED_GOALS,
    AnalysisPlanError,
    _as_int,
)


def _role_value(settings: Mapping[str, Any], key: str, count: int) -> int | None:
    value = settings.get(key)
    if value is None:
        return None
    index = _as_int(value, key, minimum=0, maximum=count - 1)
    return index


def _assign_role(
    assigned: dict[str, int],
    role: str,
    index: int,
    inputs: Sequence[Mapping[str, Any]],
    *,
    assumptions: list[str],
    source: str,
) -> None:
    if index < 0 or index >= len(inputs):
        raise AnalysisPlanError(
            f"{role} index {index} is out of range (0..{len(inputs) - 1})",
            code="INVALID_ROLE_INDEX",
            details={"role": role, "index": index, "input_count": len(inputs)},
        )
    if index in assigned.values():
        raise AnalysisPlanError(
            f"Two analysis roles point at the same input index {index}",
            code="AMBIGUOUS_ROLES",
            details={"role": role, "index": index, "assigned": dict(assigned)},
        )
    assigned[role] = index
    if source == "inferred":
        assumptions.append(
            f"{role} role inferred as inputs[{index}] ({inputs[index]['name']})."
        )


def _resolve_roles(
    kind: str,
    inputs: Sequence[Mapping[str, Any]],
    settings: Mapping[str, Any],
    assumptions: list[str],
) -> dict[str, int]:
    n = len(inputs)
    hint = _ROLE_HINTS[kind]
    vectors = [
        index for index, item in enumerate(inputs) if item["layer_type"] == "vector"
    ]
    rasters = [
        index for index, item in enumerate(inputs) if item["layer_type"] == "raster"
    ]
    polygons = [
        index for index in vectors if inputs[index]["geometry_category"] == "polygon"
    ]
    linear = [
        index
        for index in vectors
        if inputs[index]["geometry_category"] in {"point", "line"}
    ]

    assigned: dict[str, int] = {}

    def explicit(role: str) -> int | None:
        key = hint[role]
        value = _role_value(settings, key, n)
        if value is not None and role in assigned and assigned[role] != value:
            raise AnalysisPlanError(
                f"Conflicting explicit indexes for role {role!r}",
                code="CONFLICTING_SETTINGS",
                details={"role": role, "first": assigned[role], "second": value},
            )
        return value

    if kind == "reproject":
        return _reproject_roles(n, explicit, assigned, inputs, assumptions)

    if kind == "buffer":
        return _buffer_roles(explicit, vectors, assigned, inputs, assumptions, n)

    if kind == "zonal_statistics":
        return _zonal_roles(
            rasters, inputs, polygons, explicit, assigned, assumptions, n
        )

    if kind in {"clip", "proximity_clip"}:
        return _clip_roles(
            vectors, explicit, assigned, inputs, assumptions, polygons, linear, n
        )

    if kind in {"overlay", "proximity_overlay"}:
        return _overlay_roles(
            settings, kind, vectors, explicit, assigned, inputs, assumptions, n
        )

    if kind == "spatial_join":
        return _join_roles(
            vectors, explicit, assigned, inputs, assumptions, linear, polygons, n
        )

    # Unreachable: SUPPORTED_GOALS is exhaustive.
    raise AnalysisPlanError(
        f"Unsupported analysis goal {kind!r}",
        code="UNSUPPORTED_GOAL",
        details={"supported": list(SUPPORTED_GOALS)},
    )


def _require_all_used(assigned: Mapping[str, int], count: int) -> None:
    used = set(assigned.values())
    unused = [index for index in range(count) if index not in used]
    if unused:
        raise AnalysisPlanError(
            "Some inputs were not assigned to an analysis role; remove them or pass "
            "explicit role indexes",
            code="UNUSED_INPUTS",
            details={"unused_indexes": unused},
        )


def _reproject_roles(n, explicit, assigned, inputs, assumptions):
    if n != 1:
        raise AnalysisPlanError(
            "The reproject goal requires exactly one input",
            code="AMBIGUOUS_INPUTS",
            details={"input_count": n, "hint": "feature_index selects the input"},
        )
    index = explicit("input")
    _assign_role(
        assigned,
        "input",
        index if index is not None else 0,
        inputs,
        assumptions=assumptions,
        source="explicit" if index is not None else "inferred",
    )
    return assigned


def _buffer_roles(explicit, vectors, assigned, inputs, assumptions, n):
    index = explicit("features")
    if index is not None:
        if index not in vectors:
            raise AnalysisPlanError(
                "feature_index must reference a vector input for buffering",
                code="ROLE_MISMATCH",
                details={"index": index, "vector_indexes": vectors},
            )
        _assign_role(
            assigned,
            "features",
            index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    elif len(vectors) == 1:
        _assign_role(
            assigned,
            "features",
            vectors[0],
            inputs,
            assumptions=assumptions,
            source="inferred",
        )
    else:
        raise AnalysisPlanError(
            "Buffering needs exactly one vector input; pass feature_index to choose it",
            code="AMBIGUOUS_ROLES",
            details={"vector_indexes": vectors, "hint": "feature_index"},
        )
    _require_all_used(assigned, n)
    return assigned


def _zonal_roles(rasters, inputs, polygons, explicit, assigned, assumptions, n):
    if not rasters:
        raise AnalysisPlanError(
            "Zonal statistics needs a raster input",
            code="REQUIRES_RASTER",
            details={"layer_types": [item["layer_type"] for item in inputs]},
        )
    if not polygons:
        raise AnalysisPlanError(
            "Zonal statistics needs a polygon vector input",
            code="REQUIRES_POLYGON",
            details={"geometry_classes": [item["geometry_class"] for item in inputs]},
        )
    raster_index = explicit("raster")
    polygon_index = explicit("polygons")
    if raster_index is not None and raster_index not in rasters:
        raise AnalysisPlanError(
            "raster_index must reference a raster input",
            code="ROLE_MISMATCH",
            details={"index": raster_index, "raster_indexes": rasters},
        )
    if polygon_index is not None and polygon_index not in polygons:
        raise AnalysisPlanError(
            "polygon_index must reference a polygon vector input",
            code="ROLE_MISMATCH",
            details={"index": polygon_index, "polygon_indexes": polygons},
        )
    if raster_index is not None:
        _assign_role(
            assigned,
            "raster",
            raster_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if polygon_index is not None:
        _assign_role(
            assigned,
            "polygons",
            polygon_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    for role, candidates, hint_key in (
        ("raster", rasters, "raster_index"),
        ("polygons", polygons, "polygon_index"),
    ):
        if role in assigned:
            continue
        remaining = [index for index in candidates if index not in assigned.values()]
        if len(remaining) == 1:
            _assign_role(
                assigned,
                role,
                remaining[0],
                inputs,
                assumptions=assumptions,
                source="inferred",
            )
        else:
            raise AnalysisPlanError(
                f"Cannot choose the {role} input; pass {hint_key}",
                code="AMBIGUOUS_ROLES",
                details={"role": role, "candidates": remaining, "hint": hint_key},
            )
    _require_all_used(assigned, n)
    return assigned


def _clip_roles(vectors, explicit, assigned, inputs, assumptions, polygons, linear, n):
    if len(vectors) < 2:
        raise AnalysisPlanError(
            "Clip needs a feature vector and a polygon mask (two vector inputs)",
            code="REQUIRES_TWO_VECTORS",
            details={"vector_indexes": vectors},
        )
    feature_index = explicit("features")
    mask_index = explicit("mask")
    if feature_index is not None:
        if feature_index not in vectors:
            raise AnalysisPlanError(
                "feature_index must reference a vector input",
                code="ROLE_MISMATCH",
                details={"index": feature_index, "vector_indexes": vectors},
            )
        _assign_role(
            assigned,
            "features",
            feature_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if mask_index is not None:
        if mask_index not in polygons:
            raise AnalysisPlanError(
                "mask_index must reference a polygon input",
                code="ROLE_MISMATCH",
                details={"index": mask_index, "polygon_indexes": polygons},
            )
        _assign_role(
            assigned,
            "mask",
            mask_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if "features" not in assigned:
        remaining_linear = [index for index in linear if index not in assigned.values()]
        remaining_vectors = [
            index for index in vectors if index not in assigned.values()
        ]
        if len(remaining_linear) == 1:
            _assign_role(
                assigned,
                "features",
                remaining_linear[0],
                inputs,
                assumptions=assumptions,
                source="inferred",
            )
        elif len(remaining_vectors) == 1 and len(remaining_linear) == 0:
            _assign_role(
                assigned,
                "features",
                remaining_vectors[0],
                inputs,
                assumptions=assumptions,
                source="inferred",
            )
        else:
            raise AnalysisPlanError(
                "Cannot choose the feature input; pass feature_index",
                code="AMBIGUOUS_ROLES",
                details={
                    "linear_candidates": remaining_linear,
                    "vector_candidates": remaining_vectors,
                    "hint": "feature_index",
                },
            )
    if "mask" not in assigned:
        remaining_polygons = [
            index for index in polygons if index not in assigned.values()
        ]
        if len(remaining_polygons) == 1:
            _assign_role(
                assigned,
                "mask",
                remaining_polygons[0],
                inputs,
                assumptions=assumptions,
                source="inferred",
            )
        else:
            raise AnalysisPlanError(
                "Cannot choose the polygon mask; pass mask_index",
                code="AMBIGUOUS_ROLES",
                details={
                    "polygon_candidates": remaining_polygons,
                    "hint": "mask_index",
                },
            )
    _require_all_used(assigned, n)
    return assigned


def _overlay_roles(settings, kind, vectors, explicit, assigned, inputs, assumptions, n):
    operation = str(settings.get("operation") or "intersection")
    if kind == "proximity_overlay" and operation == "dissolve":
        raise AnalysisPlanError(
            "The dissolve operation is not applicable after a buffer in "
            "proximity_overlay; use overlay with the buffered layer instead",
            code="OPTION_NOT_APPLICABLE",
            details={"goal_kind": kind, "operation": operation},
        )
    if kind == "overlay" and operation == "dissolve":
        if settings.get("overlay_index") is not None:
            raise AnalysisPlanError(
                "overlay_index does not apply to the single-input dissolve operation",
                code="OPTION_NOT_APPLICABLE",
                details={"goal_kind": kind, "option": "overlay_index"},
            )
        if len(vectors) != 1:
            raise AnalysisPlanError(
                "The dissolve overlay needs exactly one vector input",
                code="REQUIRES_ONE_VECTOR",
                details={"vector_indexes": vectors},
            )
        feature_index = explicit("features")
        index = feature_index if feature_index is not None else vectors[0]
        _assign_role(
            assigned,
            "features",
            index,
            inputs,
            assumptions=assumptions,
            source="explicit" if feature_index is not None else "inferred",
        )
        _require_all_used(assigned, n)
        return assigned
    if len(vectors) != 2:
        raise AnalysisPlanError(
            "Vector overlay needs exactly two vector inputs",
            code="REQUIRES_TWO_VECTORS",
            details={"vector_indexes": vectors},
        )
    if kind == "proximity_overlay" and len(vectors) == 2:
        # The buffer is applied to the feature layer; the second is the overlay.
        pass
    feature_index = explicit("features")
    overlay_index = explicit("overlay") if kind == "overlay" else explicit("mask")
    if feature_index is not None:
        _assign_role(
            assigned,
            "features",
            feature_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if overlay_index is not None:
        _assign_role(
            assigned,
            "overlay",
            overlay_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if "features" not in assigned or "overlay" not in assigned:
        remaining = [index for index in vectors if index not in assigned.values()]
        if len(remaining) == 2:
            operation = str(settings.get("operation") or "intersection")
            if kind == "overlay" and operation == "difference":
                raise AnalysisPlanError(
                    f"The {operation} overlay is order-sensitive; pass feature_index "
                    "and overlay_index",
                    code="AMBIGUOUS_ROLES",
                    details={"vector_indexes": vectors, "operation": operation},
                )
            for role, index in zip(("features", "overlay"), remaining):
                _assign_role(
                    assigned,
                    role,
                    index,
                    inputs,
                    assumptions=assumptions,
                    source="inferred",
                )
        elif len(remaining) == 1:
            role = "features" if "features" not in assigned else "overlay"
            _assign_role(
                assigned,
                role,
                remaining[0],
                inputs,
                assumptions=assumptions,
                source="inferred",
            )
        else:
            raise AnalysisPlanError(
                "Cannot choose the overlay inputs",
                code="AMBIGUOUS_ROLES",
                details={"vector_indexes": vectors, "assigned": dict(assigned)},
            )
    _require_all_used(assigned, n)
    return assigned


def _join_roles(vectors, explicit, assigned, inputs, assumptions, linear, polygons, n):
    if len(vectors) != 2:
        raise AnalysisPlanError(
            "A spatial join needs exactly two vector inputs",
            code="REQUIRES_TWO_VECTORS",
            details={"vector_indexes": vectors},
        )
    target_index = explicit("target")
    join_index = explicit("join")
    if target_index is not None:
        _assign_role(
            assigned,
            "target",
            target_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if join_index is not None:
        _assign_role(
            assigned,
            "join",
            join_index,
            inputs,
            assumptions=assumptions,
            source="explicit",
        )
    if "target" not in assigned or "join" not in assigned:
        remaining = [index for index in vectors if index not in assigned.values()]
        if len(remaining) == 2:
            if len(linear) == 1 and len(polygons) == 1:
                _assign_role(
                    assigned,
                    "target",
                    linear[0],
                    inputs,
                    assumptions=assumptions,
                    source="inferred",
                )
                _assign_role(
                    assigned,
                    "join",
                    polygons[0],
                    inputs,
                    assumptions=assumptions,
                    source="inferred",
                )
            else:
                raise AnalysisPlanError(
                    "Cannot choose the spatial join target/join layers; pass "
                    "target_index and join_index",
                    code="AMBIGUOUS_ROLES",
                    details={
                        "linear_indexes": linear,
                        "polygon_indexes": polygons,
                        "hint": "target_index/join_index",
                    },
                )
        else:
            raise AnalysisPlanError(
                "Cannot choose the spatial join target/join layers",
                code="AMBIGUOUS_ROLES",
                details={"remaining": remaining, "assigned": dict(assigned)},
            )
    _require_all_used(assigned, n)
    return assigned
