"""Published grid and scoring rules, shared by the runner and reference."""

CRS = 5070
CELL = 30
BOUNDS = (1533900, 1546200, 1543200, 1554300)
WIDTH = (BOUNDS[2] - BOUNDS[0]) // CELL
HEIGHT = (BOUNDS[3] - BOUNDS[1]) // CELL
HALO = 40
NODATA = -9999
LAND = {
    1: ("Developed", "#bb6652", 1.0),
    2: ("Agriculture", "#d9b367", 0.7),
    3: ("Herbaceous", "#cbd88c", 0.8),
    4: ("Shrubland", "#81995d", 0.5),
    5: ("Forest", "#355d4f", 0.3),
    6: ("Water", "#6199bc", None),
    7: ("Sediment", "#baac9f", 0.2),
}
WEIGHTS = (0.45, 0.35, 0.20)
BREAKS = (0.403, 0.657, 0.801)
CLASSES = {
    1: ("Very low (<0.403)", "#7e3038"),
    2: ("Low (0.403 to <0.657)", "#d89159"),
    3: ("Moderate (0.657 to <0.801)", "#d4c86c"),
    4: ("High (0.801 to 1.000)", "#327763"),
}
ATOL = RTOL = 1e-5
# Float32 Horn sums can round before the directional subtraction.
SLOPE_ATOL_DEGREES = 5e-5
