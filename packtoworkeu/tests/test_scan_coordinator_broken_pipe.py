"""Windows multiprocessing pipes may report EOF as BrokenPipeError."""

import inspect

from packtoworkeu.application.scan_coordinator import ScanCoordinator, _poll_connection


class _PollingPipe:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.timeouts = []

    def poll(self, timeout=0.0):
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return self.result


def test_closed_windows_worker_pipe_is_treated_as_eof():
    # CPython on Windows can raise these from Connection.poll() once a child
    # closes its writer or is force-terminated, rather than returning False.
    for error in (
        BrokenPipeError(109, "The pipe has been ended"),
        OSError(232, "The pipe is being closed"),
        EOFError(),
    ):
        pipe = _PollingPipe(error=error)
        assert _poll_connection(pipe, 0.05) is None
        assert pipe.timeouts == [0.05]


def test_connection_poll_preserves_readiness_result():
    ready = _PollingPipe(result=True)
    empty = _PollingPipe(result=False)
    assert _poll_connection(ready, 0.05) is True
    assert _poll_connection(empty, 0.0) is False


def test_scan_worker_receive_loop_uses_closed_pipe_aware_polling():
    source = inspect.getsource(ScanCoordinator.start)
    assert source.count("_poll_connection(receiver") == 2
    assert "receiver.poll(" not in source


def test_packaging_smoke_closes_temp_database_connections():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    smoke = (root / "packtoworkeu/scripts/packaging_smoke.py").read_text()
    process = (root / "packtoworkeu/application/scan_process.py").read_text()
    # sqlite3.Connection.__exit__ commits/rolls back but leaves the handle
    # open; Windows refuses TemporaryDirectory deletion while it is open.
    assert "with sqlite3.connect(" not in smoke
    assert smoke.count("closing(sqlite3.connect(") == 2
    assert "with closing(sqlite3.connect(str(db_path),timeout=1))" in process
