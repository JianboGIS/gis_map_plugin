"""CGCS2000 Gauss-Kruger projection recommendations.

All zone metadata lives in ``templates/crs_zones.json``.  This module contains
only lookup/selection logic, so new zones or policy changes do not require
touching business code.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any, Iterable, Mapping

TEMPLATE_PACKAGE = "gismap_mcp.templates"
TEMPLATE_NAME = "crs_zones.json"


@dataclass(frozen=True)
class ZoneConfig:
    epsg: int
    name: str
    zone_width: int
    central_meridian: float
    zone: int | None = None
    easting_convention: str = "zone"
    false_easting: int = 500000

    @property
    def authid(self) -> str:
        return f"EPSG:{self.epsg}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "epsg": self.epsg,
            "authid": self.authid,
            "name": self.name,
            "zone_width": self.zone_width,
            "zone": self.zone,
            "central_meridian": self.central_meridian,
            "easting_convention": self.easting_convention,
        }


@dataclass(frozen=True)
class ZoneTable:
    geographic_crs_authids: frozenset[str]
    china_extent: dict[str, float]
    default_zone_width: int
    default_easting_convention: str
    zones: tuple[ZoneConfig, ...]

    def candidates(self, zone_width: int) -> list[ZoneConfig]:
        return [z for z in self.zones if z.zone_width == zone_width]

    def by_epsg(self, epsg: int) -> ZoneConfig | None:
        for zone in self.zones:
            if zone.epsg == epsg:
                return zone
        return None


def _zone_from_mapping(item: Mapping[str, Any]) -> ZoneConfig:
    return ZoneConfig(
        epsg=int(item["epsg"]),
        name=str(item["name"]),
        zone_width=int(item["zone_width"]),
        central_meridian=float(item["central_meridian"]),
        zone=int(item["zone"]) if item.get("zone") is not None else None,
        easting_convention=str(item.get("easting_convention", "zone")),
        false_easting=int(item.get("false_easting", 500000)),
    )


@lru_cache(maxsize=4)
def load_zone_table(path: str | None = None) -> ZoneTable:
    """Load and validate the projection configuration."""

    if path is None:
        raw = (
            resources.files(TEMPLATE_PACKAGE)
            .joinpath(TEMPLATE_NAME)
            .read_text(encoding="utf-8")
        )
    else:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read()

    data = json.loads(raw)
    zones = tuple(_zone_from_mapping(item) for item in data["zones"])
    if not zones:
        raise ValueError("CRS zone configuration contains no zones")

    seen: set[int] = set()
    for zone in zones:
        if zone.epsg in seen:
            raise ValueError(
                f"Duplicate EPSG code in CRS zone configuration: {zone.epsg}"
            )
        seen.add(zone.epsg)
        if zone.zone_width not in (3, 6):
            raise ValueError(
                f"Unsupported zone width {zone.zone_width} for EPSG:{zone.epsg}"
            )

    return ZoneTable(
        geographic_crs_authids=frozenset(
            str(v).upper()
            for v in data.get("geographic_crs_authids", ["EPSG:4326", "EPSG:4490"])
        ),
        china_extent={k: float(v) for k, v in data["china_extent"].items()},
        default_zone_width=int(data.get("defaults", {}).get("zone_width", 3)),
        default_easting_convention=str(
            data.get("defaults", {}).get("easting_convention", "zone")
        ),
        zones=zones,
    )


def normalize_authid(authid: str | None) -> str:
    if not authid:
        return ""
    text = str(authid).strip().upper()
    if text.startswith("URN:OGC:DEF:CRS:"):
        text = "OGC:" + text.rsplit(":", 1)[-1]
    return text


def is_geographic_authid(authid: str | None) -> bool:
    return normalize_authid(authid) in load_zone_table().geographic_crs_authids


def is_inside_china(
    bbox: Iterable[float] | None,
    *,
    table: ZoneTable | None = None,
) -> bool:
    """Return True when the bbox centre falls inside the configured China extent.

    Deliberately uses the layer centre rather than full containment: cross-border
    datasets should still receive a practical projection recommendation.
    """

    if bbox is None:
        return False
    try:
        min_x, min_y, max_x, max_y = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) for v in (min_x, min_y, max_x, max_y)):
        return False
    if min_x > max_x or min_y > max_y:
        return False

    table = table or load_zone_table()
    centre_x = (min_x + max_x) / 2.0
    centre_y = (min_y + max_y) / 2.0
    extent = table.china_extent
    return (
        extent["min_lon"] <= centre_x <= extent["max_lon"]
        and extent["min_lat"] <= centre_y <= extent["max_lat"]
    )


def recommend_cgcs2000(
    longitude: float,
    latitude: float | None = None,
    *,
    zone_width: int | None = None,
    easting_convention: str | None = None,
    table: ZoneTable | None = None,
) -> dict[str, Any] | None:
    """Return the best CGCS2000 Gauss-Kruger CRS for a longitude.

    ``longitude`` may be a single value or the centre longitude of a bbox.
    Returns ``None`` when the point lies outside the configured China extent.
    """

    table = table or load_zone_table()
    zone_width = int(zone_width or table.default_zone_width)
    easting_convention = easting_convention or table.default_easting_convention

    if latitude is not None and not is_inside_china(
        [longitude, latitude, longitude, latitude], table=table
    ):
        return None
    if zone_width not in (3, 6):
        raise ValueError(f"zone_width must be 3 or 6, got {zone_width}")
    if easting_convention not in {"zone", "cm"}:
        raise ValueError(
            f"easting_convention must be 'zone' or 'cm', got {easting_convention}"
        )

    candidates = table.candidates(zone_width)
    matching = [z for z in candidates if z.easting_convention == easting_convention]
    if not matching:
        return None

    best = min(matching, key=lambda z: abs(z.central_meridian - float(longitude)))
    distance = abs(best.central_meridian - float(longitude))

    zone_number = None
    if zone_width == 3:
        zone_number = int(math.floor((float(longitude) + 1.5) / 3.0))
    else:
        # 6-degree zones are numbered 1..60; zone 1 spans 0E-6E with CM 3E.
        # Use floor(lon/6)+1 so 116.4E -> zone 20 (CM 117E), matching China.
        zone_number = int(math.floor(float(longitude) / 6.0)) + 1
    return {
        "epsg": best.epsg,
        "authid": best.authid,
        "name": best.name,
        "zone_width": best.zone_width,
        "zone": best.zone,
        "computed_zone": zone_number,
        "central_meridian": best.central_meridian,
        "longitude_offset_degrees": round(distance, 6),
        "easting_convention": best.easting_convention,
    }


def recommend_for_bbox(
    bbox: Iterable[float] | None,
    *,
    zone_width: int | None = None,
    easting_convention: str | None = None,
    table: ZoneTable | None = None,
) -> dict[str, Any] | None:
    """Recommend a projection for a layer bbox in geographic coordinates."""

    if bbox is None:
        return None
    try:
        min_x, min_y, max_x, max_y = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    table = table or load_zone_table()
    if not is_inside_china([min_x, min_y, max_x, max_y], table=table):
        return None
    centre_x = (min_x + max_x) / 2.0
    centre_y = (min_y + max_y) / 2.0
    return recommend_cgcs2000(
        centre_x,
        centre_y,
        zone_width=zone_width,
        easting_convention=easting_convention,
        table=table,
    )


def recommendation_for_layer(
    authid: str | None,
    is_geographic: bool | None,
    bbox: Iterable[float] | None,
    *,
    zone_width: int | None = None,
    easting_convention: str | None = None,
) -> dict[str, Any] | None:
    """High-level helper used by the worker to annotate layer metadata."""

    geographic = is_geographic
    if geographic is None:
        geographic = is_geographic_authid(authid)
    if not geographic:
        return None
    return recommend_for_bbox(
        bbox, zone_width=zone_width, easting_convention=easting_convention
    )
