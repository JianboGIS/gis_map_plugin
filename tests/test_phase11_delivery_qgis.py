"""Run one Phase 11.0 ``deliver_analysis`` call inside the QGIS Python runtime.

Invoked as a subprocess by ``test_phase11_delivery_integration.py``::

    <qgis-python> test_phase11_delivery_qgis.py request.json result.json

The request JSON holds ``output_dir``, ``plan``, ``results`` and ``make_map``.
The returned delivery payload is written to ``result.json`` as UTF-8 JSON.
"""

if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path

    from qgis.core import QgsApplication, QgsProject

    app = QgsApplication([], True)
    app.initQgis()
    try:
        from gismap_mcp.qgis_worker.analysis_delivery import deliver_analysis

        request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        payload = deliver_analysis(
            output_dir=request["output_dir"],
            plan=request["plan"],
            results=request["results"],
            make_map=request["make_map"],
        )
        Path(sys.argv[2]).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    finally:
        try:
            QgsProject.instance().clear()
        finally:
            app.exitQgis()
