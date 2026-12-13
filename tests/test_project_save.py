from unittest.mock import Mock

import pytest

from gismap_mcp.qgis_worker.layout import LayoutError, save_project


def test_transient_write_failure(tmp_path):
    project = Mock()
    project.write.side_effect = [False, True]
    path = tmp_path / "new.qgz"
    assert save_project(project, path) == str(path.resolve())
    assert project.write.call_count == 2


@pytest.mark.parametrize("state", ["existing", "partial", "concurrent", "missing"])
def test_project_retry_boundary(tmp_path, monkeypatch, state):
    path = tmp_path / "example.qgz"
    if state == "existing":
        path.write_bytes(b"existing")

    def write(name):
        if state == "partial":
            path.write_bytes(b"partial")
        return False

    if state == "concurrent":
        monkeypatch.setattr("time.sleep", lambda _: path.write_bytes(b"concurrent"))
    project = Mock()
    project.write.side_effect = write
    project.error.return_value = "write failed"
    with pytest.raises(LayoutError) as failure:
        save_project(project, path)
    count = 2 if state == "missing" else 1
    assert project.write.call_count == count
    assert failure.value.code == "PROJECT_SAVE_ERROR"
    assert failure.value.details["write_errors"] == ["write failed"] * count
    if state != "missing":
        assert path.read_bytes() == state.encode()
