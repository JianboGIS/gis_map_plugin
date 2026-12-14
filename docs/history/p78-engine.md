# Phase 7.8 raster algebra and persistent workflow cache

The existing turbo entry point still aligns differing grids with GDAL before algebra.
Each NumPy evaluation covers up to 524,288 cells, splitting columns too for
exceptionally wide grids. Float32 conversion, input validity and expression
temporaries are local to the window. The source, aligned GDAL rasters and final
Float32 result remain full size. Complexity and number of inputs affect the
temporary memory per cell. Unsupported operations retain the existing fallback.

## Measurements on Windows, QGIS 3.44.15

Local command in this worktree was
`& $py output_demo/p78/run.py` (scratch harness, excluded from Git).
Two separate QGIS Python processes loaded the f982e0e turbo module and the
updated module respectively, with GISMAP_TURBO=1. Each stored a 4096 by 4096
Float32 arange array in mem://a with EPSG:3857, unit north-up pixels and
NoData 0. Timing and tracemalloc began after input allocation and covered
fast_raster_calculator with expression `sqrt(a@1+1) + a@1/(a@1+2)` to mem://out.

| Module | Seconds | Peak traced bytes |
| --- | ---: | ---: |
| f982e0e | 0.255 | 218112294 |
| Windowed | 0.289 | 73951312 |

Both reported gismap:numpy_rastercalc and output SHA256
`ffda8e71455015159c60856e0eb2acc1234a69e3aa119a508fafd74102292758`.
This single sample cost 34 ms more for 66% lower traced peak. It excludes
process RSS, disk output and warp costs. The real QGIS parity suite separately
checks shifted grids and the native calculator.

## Cache behavior

Workflow input keys include full SHA256 even above 16 MiB. Duplicate paths
within one fingerprint reuse their digest. Saving hashes during the copy.
A hit verifies both existing targets and blobs, touching metadata for LRU
unless timestamps need updating. Missing or damaged targets are staged and
hashed in one pass. Changed external sidecars cause a miss. Sidecars explicitly
listed as outputs participate in the same transaction. Use a private cache
directory distinct from output folders.

A thread mutex and OS file lock serialize cooperating readers, writers and
eviction within a cache root. Publication keeps sibling backups through metadata
commit. This requires temporary disk space and can serialize long reads.
Ordinary commit exceptions roll back. Process termination, power loss,
unsynchronized external writers and failures during rollback are outside this
guarantee. The persistent lock file is intentional.

The 20 MiB zero-filled file test measured 0.321 s save, 0.158 s intact hit
and 0.213 s rejected restore after changing both copies at offset 1234567
while preserving size and mtime. Key construction is excluded. Full reads
retain corruption detection at linear I/O cost. Timings are single observations.

## Verification

From the worktree in PowerShell run

~~~powershell
$env:PYTHONPATH="$PWD\src"
$py="F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe"
$d="$PWD/output_demo/p78"
New-Item -ItemType Directory -Force $d | Out-Null
$env:TEMP=$env:TMP=$env:GISMAP_CACHE_DIR=$d
& $py -m pytest -q -s -p no:cacheprovider tests/test_p78_engine.py tests/test_turbo_parity.py tests/test_p71_engine.py tests/test_turbo_workflow.py tests/test_publication_regressions.py
~~~

The concurrency regressions cover six threads and two spawned Windows
processes sharing one key. The process test synchronizes both writers, checks
cache hits and restores a deleted output after both workers exit. It does not
measure lock throughput or simulate power loss. Non-Windows lock behavior
remains unverified.
