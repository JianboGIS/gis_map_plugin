"""Server-side planning for direct Python backend, DAG and batch requests."""
from .base import BackendError


def _hosted(action, params):
    if action != "create_map_layout" or not isinstance(params, dict):
        return False
    loop = params.get("quality_loop")
    return isinstance(loop, dict) and ("paper" in loop or "vision" in loop)


def dispatch(backend, action, params):
    """Return None for ordinary work, leaving dispatch inside the QGIS process."""
    if action == "run_qgis_algorithm":
        algorithm = params.get("algorithm_id")
        options = params.get("parameters")
        if not isinstance(options, dict):
            return None
        if algorithm == "gismap:workflow":
            steps = options.get("steps")
            if isinstance(steps, list) and any(
                isinstance(s, dict) and _hosted(s.get("action"), s.get("params"))
                for s in steps
            ):
                from ..qgis_worker.workflow import run_workflow
                # Inter-process requests cannot share a worker's mem:// store.
                disk_steps = [
                    dict(s, persist=True) if isinstance(s, dict) else s for s in steps
                ]
                return run_workflow(
                    dict(options, steps=disk_steps, use_cache=False),
                    executor=backend.execute,
                )
        if algorithm == "gismap:batch":
            items = options.get("items")
            if isinstance(items, list) and any(
                _hosted(options.get("action"), item) for item in items
            ):
                from ..qgis_worker.workflow import run_batch
                return run_batch(options, executor=backend.execute)
    if not _hosted(action, params):
        return None
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from ..vision import PublicationRouter

    router = PublicationRouter()
    router.paper_workers = lambda: getattr(backend, "pool_size", 1)
    router.render_layout = lambda **job: backend.execute(action, job)

    def publish():
        _, result = asyncio.run(router.publish_map(action, params))
        return result

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return publish()
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(publish).result()
    except (ValueError, TypeError, KeyError) as exc:
        raise BackendError(str(exc), code="INVALID_PARAMETER") from exc
