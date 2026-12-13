"""Contract tests for the pure-Python Phase 8.5 layout review."""

import json
import random

import pytest

from gismap_mcp.review85 import MAX_COLLISIONS, TOUCH_TOLERANCE_MM, assess_layout


def box(item_id, bbox, kind="text", parent_id=None):
    """Build one layout item in the documented wire shape."""

    item = {"id": item_id, "kind": kind, "bbox_mm": list(bbox)}
    if parent_id is not None:
        item["parent_id"] = parent_id
    return item


def test_clean_layout_scores_100_and_returns_only_contract_keys():
    items = [
        box("map", (0, 0, 100, 100), "map"),
        box("title", (5, 4, 90, 8), "title"),
        box("legend", (5, 70, 30, 20), "legend"),
        box("scale", (65, 90, 25, 4), "scale"),
        box("north", (90, 20, 8, 8), "north"),
    ]
    result = assess_layout(items, [100, 100])
    assert set(result) == {
        "score",
        "collisions",
        "overflow",
        "missing_labels",
        "collision_count",
    }
    assert result == {
        "score": 100.0,
        "collisions": [],
        "overflow": [],
        "missing_labels": 0,
        "collision_count": 0,
    }
    json.dumps(result, allow_nan=False)


def test_overlapping_text_labels_collide_and_lower_the_score():
    result = assess_layout(
        [box("a", (10, 10, 30, 10)), box("b", (25, 15, 30, 10))], [100, 100]
    )
    assert result["collisions"] == [["a", "b"]]
    assert result["collision_count"] == 1
    assert result["score"] == 93.0
    assert result["overflow"] == []


def test_map_is_a_backdrop_for_every_foreground_kind():
    items = [
        box("map", (0, 0, 100, 100), "map"),
        box("label", (10, 10, 20, 5), "label"),
        box("legend", (50, 50, 20, 10), "legend"),
        box("scale", (70, 80, 20, 3), "scale"),
        box("inset", (80, 5, 15, 15), "inset"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == []
    assert result["collision_count"] == 0
    assert result["score"] == 100.0


def test_map_kind_is_normalised_before_backdrop_check():
    items = [
        box("map", (0, 0, 100, 100), "  MAP  "),
        box("label", (10, 10, 20, 5), "label"),
    ]
    assert assess_layout(items, [100, 100])["collision_count"] == 0


def test_parent_child_overlap_is_intentional():
    items = [
        box("legend", (10, 10, 40, 30), "legend"),
        box("label", (12, 12, 20, 5), "label", parent_id="legend"),
        box("caption", (15, 25, 30, 5), "text", parent_id="legend"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == []
    assert result["score"] == 100.0


def test_siblings_under_the_same_parent_still_collide():
    items = [
        box("legend", (10, 10, 50, 40), "legend"),
        box("a", (12, 12, 20, 10), "label", parent_id="legend"),
        box("b", (20, 14, 20, 10), "label", parent_id="legend"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == [["a", "b"]]
    assert result["collision_count"] == 1


def test_deeper_ancestors_are_also_intentional():
    items = [
        box("panel", (10, 10, 60, 50), "legend"),
        box("legend", (12, 12, 40, 30), "legend", parent_id="panel"),
        box("label", (14, 14, 20, 5), "label", parent_id="legend"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == []
    assert result["score"] == 100.0


def test_unknown_parent_does_not_grant_containment():
    items = [
        box("a", (10, 10, 20, 10), "label", parent_id="missing"),
        box("b", (15, 12, 20, 10), "label", parent_id="missing"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == [["a", "b"]]


def test_touching_and_sub_tolerance_overlaps_are_not_collisions():
    items = [
        box("a", (10, 10, 20, 10)),
        box("b", (30, 10, 20, 10)),  # shares a.right == b.left
        box("c", (10, 20, 20, 10)),  # shares a.bottom == c.top
        box("near", (50, 10, 20, 10)),
        box("near2", (69.96, 10, 20, 10)),  # 0.04 mm overlap
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == []
    assert result["collision_count"] == 0
    assert result["score"] == 100.0


def test_overlap_just_beyond_tolerance_is_a_collision():
    items = [
        box("a", (50, 40, 20, 10)),
        box("b", (69.94, 40, 20, 10)),  # 0.06 mm overlap
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == [["a", "b"]]
    assert result["collision_count"] == 1


def test_zero_area_items_never_collide():
    items = [
        box("line", (10, 10, 0, 20)),
        box("line2", (10, 10, 0, 20)),
        box("point", (10, 30, 20, 0)),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == []
    assert result["overflow"] == []
    assert result["score"] == 100.0


def test_overflow_is_reported_in_input_order():
    items = [
        box("left_ok", (-0.04, 20, 10, 10)),
        box("right_bad", (95, 10, 5.06, 10)),
        box("left_bad", (-0.06, 40, 10, 10)),
        box("bottom_bad", (10, 95, 10, 5.06)),
        box("top_bad", (30, -0.06, 10, 10)),
        box("bottom_ok", (50, 95, 10, 5.04)),
        box("edge", (0, 0, 100, 100), "map"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["overflow"] == [
        "right_bad",
        "left_bad",
        "bottom_bad",
        "top_bad",
    ]
    assert result["collisions"] == []
    assert result["score"] == 55.0


def test_map_overflow_is_still_reported():
    result = assess_layout(
        [box("map", (0, 0, 110, 100), "map")], [100, 100]
    )
    assert result["overflow"] == ["map"]
    assert result["score"] == 88.0


def test_missing_labels_are_echoed_and_penalised():
    clean = assess_layout([], [100, 100])
    missing = assess_layout([], [100, 100], missing_labels=3)
    assert clean["score"] == 100.0
    assert missing["missing_labels"] == 3
    assert missing["score"] == 82.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, 0),
        (3, 3),
        (-4, 0),
        (True, 0),
        (2.9, 2),
        (2.0, 2),
        (float("nan"), 0),
        (float("inf"), 0),
        ("4", 0),
        (None, 0),
        (10**9, 10**9),
    ],
)
def test_missing_labels_coercion(raw, expected):
    assert (
        assess_layout([], [100, 100], missing_labels=raw)["missing_labels"] == expected
    )


def test_exact_collision_pair_order_follows_input_order():
    items = [
        box("a", (0, 0, 20, 20)),
        box("b", (5, 5, 20, 20)),
        box("c", (10, 10, 20, 20)),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collisions"] == [["a", "b"], ["a", "c"], ["b", "c"]]
    assert result["collision_count"] == 3
    assert result["score"] == 79.0


def test_result_is_deterministic():
    items = [
        box("legend", (10, 10, 50, 30), "legend"),
        box("a", (12, 12, 20, 10), "label", parent_id="legend"),
        box("b", (14, 14, 20, 10), "label", parent_id="legend"),
        box("scale", (70, 80, 20, 3), "scale"),
    ]
    first = json.dumps(assess_layout(items, [100, 100]), sort_keys=True)
    second = json.dumps(assess_layout(items, [100, 100]), sort_keys=True)
    assert first == second


def test_dense_non_overlapping_grid_is_collision_free():
    items = [
        box(f"r{row:02d}c{col:02d}", (col * 2.0, row * 2.0, 1.0, 1.0))
        for row in range(40)
        for col in range(40)
    ]
    result = assess_layout(items, [100, 100])
    assert result["collision_count"] == 0
    assert result["overflow"] == []
    assert result["score"] == 100.0


def test_dense_all_overlap_counts_every_pair_and_caps_the_list():
    count = 30
    items = [box(f"i{index:02d}", (10, 10, 10, 10)) for index in range(count)]
    result = assess_layout(items, [100, 100])
    expected = count * (count - 1) // 2
    assert result["collision_count"] == expected
    assert len(result["collisions"]) == MAX_COLLISIONS
    pairs = [tuple(pair) for pair in result["collisions"]]
    assert len(set(pairs)) == len(pairs)
    assert pairs == sorted(pairs)
    assert pairs[0] == ("i00", "i01")
    assert result["score"] == 50.0


def test_score_is_clamped_to_zero_for_many_problems():
    items = [
        box(f"x{index}", (200 + index * 0.01, 10, 10, 10))
        for index in range(10)
    ]
    result = assess_layout(items, [100, 100], missing_labels=10)
    assert result["score"] == 0.0


def test_invalid_entries_are_skipped_without_crashing():
    valid = box("ok", (0, 0, 10, 10))
    bad = [
        None,
        3,
        {},
        {"id": ""},
        {"id": 5, "kind": "text", "bbox_mm": [0, 0, 1, 1]},
        {"id": "nan", "kind": "text", "bbox_mm": [0, 0, float("nan"), 1]},
        {"id": "neg", "kind": "text", "bbox_mm": [0, 0, -1, 1]},
        {"id": "short", "kind": "text", "bbox_mm": [0, 0, 1]},
    ]
    result = assess_layout([valid, *bad], [100, 100])
    assert result["overflow"] == []
    assert result["collisions"] == []
    assert result["collision_count"] == 0
    assert result["score"] == 90.0
    json.dumps(result, allow_nan=False)


def test_duplicate_ids_keep_the_first_valid_item():
    result = assess_layout(
        [box("a", (0, 0, 10, 10)), box("a", (20, 20, 10, 10))], [100, 100]
    )
    assert result["overflow"] == []
    assert result["collisions"] == []
    assert result["score"] == 98.0


def test_an_invalid_first_duplicate_does_not_block_a_later_valid_one():
    result = assess_layout(
        [
            {"id": "a", "kind": "text", "bbox_mm": [0, 0, 10]},
            box("a", (0, 0, 10, 10)),
        ],
        [100, 100],
    )
    assert result["overflow"] == []
    assert result["score"] == 98.0


@pytest.mark.parametrize(
    "items",
    [None, [], (), [None, 3, "x", {}], {"id": "a"}, "not a list", 42],
)
def test_malformed_containers_never_raise(items):
    result = assess_layout(items, [100, 100])
    assert 0.0 <= result["score"] <= 100.0
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "page",
    [
        None,
        [0, 100],
        [100, -1],
        [float("nan"), 100],
        [float("inf"), 100],
        "100x100",
        {"width": 100, "height": 100},
        [100],
        True,
    ],
)
def test_malformed_page_marks_every_valid_item_as_overflow(page):
    items = [box("a", (0, 0, 10, 10)), box("map", (0, 0, 100, 100), "map")]
    result = assess_layout(items, page)
    assert result["score"] == 0.0
    assert result["overflow"] == ["a", "map"]
    json.dumps(result, allow_nan=False)


def test_unknown_kind_is_treated_as_other_and_can_collide():
    result = assess_layout(
        [
            box("a", (0, 0, 20, 20), "bogus"),
            box("b", (5, 5, 20, 20), "other"),
        ],
        [100, 100],
    )
    assert result["collisions"] == [["a", "b"]]
    assert result["collision_count"] == 1


def test_parent_cycle_terminates_and_is_treated_as_a_family():
    items = [
        box("a", (0, 0, 20, 20), "legend", parent_id="b"),
        box("b", (5, 5, 20, 20), "legend", parent_id="a"),
    ]
    result = assess_layout(items, [100, 100])
    assert result["collision_count"] == 0
    assert result["score"] == 100.0


def test_generator_input_is_consumed_once():
    items = (box(name, (index * 10, 0, 5, 5)) for index, name in enumerate(["a", "b"]))
    result = assess_layout(items, [100, 100])
    assert result["collision_count"] == 0
    assert result["overflow"] == []


def test_huge_numbers_are_rejected_without_overflow_errors():
    result = assess_layout(
        [
            {"id": "huge", "kind": "text", "bbox_mm": [0, 0, 10**400, 10]},
            box("ok", (0, 0, 10, 10)),
        ],
        [100, 100],
        missing_labels=10**400,
    )
    assert result["overflow"] == []
    assert result["missing_labels"] == 10**400
    assert result["score"] == 68.0  # 2 for the malformed item, 30 for labels
    json.dumps(result, allow_nan=False)


def _naive_review(items, page):
    """Straightforward quadratic reference used to validate the sweep line."""

    width, height = page
    by_id = {item["id"]: item for item in items}
    tolerance = TOUCH_TOLERANCE_MM

    def ancestors(item_id):
        found = set()
        current = by_id[item_id].get("parent_id")
        while current in by_id and current not in found:
            found.add(current)
            current = by_id[current].get("parent_id")
        return found

    overflow = []
    for item in items:
        x, y, box_width, box_height = item["bbox_mm"]
        if (
            x < -tolerance
            or y < -tolerance
            or x + box_width > width + tolerance
            or y + box_height > height + tolerance
        ):
            overflow.append(item["id"])

    collisions = []
    for first in range(len(items)):
        for second in range(first + 1, len(items)):
            left, right = items[first], items[second]
            if left["kind"] == "map" or right["kind"] == "map":
                continue
            lx, ly, lw, lh = left["bbox_mm"]
            rx, ry, rw, rh = right["bbox_mm"]
            if lw <= 0 or lh <= 0 or rw <= 0 or rh <= 0:
                continue
            if min(lx + lw, rx + rw) - max(lx, rx) <= tolerance:
                continue
            if min(ly + lh, ry + rh) - max(ly, ry) <= tolerance:
                continue
            if left["id"] in ancestors(right["id"]):
                continue
            if right["id"] in ancestors(left["id"]):
                continue
            collisions.append([left["id"], right["id"]])
    return overflow, collisions


def test_sweep_line_matches_a_naive_quadratic_reference():
    rng = random.Random(20250805)
    kinds = ["text", "label", "title", "legend", "map", "scale", "north", "inset"]
    for _ in range(30):
        items = []
        for index in range(14):
            item = {
                "id": f"item{index}",
                "kind": rng.choice(kinds),
                "bbox_mm": [
                    round(rng.uniform(-8, 96), 1),
                    round(rng.uniform(-8, 96), 1),
                    round(rng.uniform(0, 30), 1),
                    round(rng.uniform(0, 30), 1),
                ],
            }
            if index and rng.random() < 0.25:
                item["parent_id"] = f"item{rng.randrange(index)}"
            items.append(item)
        expected_overflow, expected_collisions = _naive_review(items, [100, 100])
        result = assess_layout(items, [100, 100])
        assert result["overflow"] == expected_overflow
        assert result["collisions"] == expected_collisions
        assert result["collision_count"] == len(expected_collisions)
