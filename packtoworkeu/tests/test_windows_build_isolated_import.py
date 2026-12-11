"""Regression for the Windows build's isolated-Python package lookup."""
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_isolated_runner_imports_project_module_from_another_working_directory(tmp_path):
    runner = ROOT / "build_hooks" / "run_project_module.py"
    completed = subprocess.run(
        [sys.executable, "-I", "-S", str(runner), "packtoworkeu.paths"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_windows_build_self_check_uses_isolated_project_module_runner():
    script = (ROOT / "build_exe.ps1").read_text(encoding="utf-8")
    assert ("Invoke-BuildPython (Join-Path $Root "
            "'build_hooks\\run_project_module.py') "
            "packtoworkeu.main --self-check-runtime") in script
    assert "Invoke-BuildPython -m packtoworkeu.main --self-check-runtime" not in script


def test_runtime_check_closes_temporary_file_logger_before_directory_cleanup(
        monkeypatch, tmp_path):
    import logging
    import tempfile

    from packtoworkeu.services import runtime_integrity

    real_temporary_directory = tempfile.TemporaryDirectory
    created = []
    captured = {}
    root_logger = logging.getLogger()
    previous_handlers = tuple(root_logger.handlers)

    def tracked_temporary_directory(*args, **kwargs):
        instance = real_temporary_directory(*args, **kwargs)
        created.append(Path(instance.name))
        return instance

    def fake_check_runtime():
        log_path = (Path(os.environ["PACKTOWORKEU_DATA_DIR"])
                    / "scan_output" / "ats_scraper_errors.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_path, encoding="utf-8")
        root_logger.addHandler(handler)
        captured["handler"] = handler
        return []

    monkeypatch.setattr(tempfile, "TemporaryDirectory", tracked_temporary_directory)
    monkeypatch.setattr(runtime_integrity, "check_runtime", fake_check_runtime)
    env_keys = ("PACKTOWORKEU_DATA_DIR", "PACKTOWORKEU_DB_PATH")
    previous_env = {key: os.environ.get(key) for key in env_keys}
    try:
        assert runtime_integrity.isolated_check(lambda _line: None) == 0
    finally:
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    handler = captured["handler"]
    assert handler.stream is None
    assert handler not in root_logger.handlers
    assert tuple(root_logger.handlers) == previous_handlers
    assert created and not created[0].exists()
