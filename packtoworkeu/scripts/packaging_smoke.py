"""Isolated, offline Qt startup smoke used only by the packaging CLI flag."""
from __future__ import annotations
from contextlib import closing
import gc
import os
import tempfile
import time
import traceback
from pathlib import Path


def _private_ini_settings(organization, application):
    # The named QSettings(org, app) overload ignores setDefaultFormat and uses
    # NativeFormat. Explicit format/scope are required to avoid native HKCU.
    from PySide6.QtCore import QSettings
    return QSettings(QSettings.IniFormat, QSettings.UserScope, organization, application)


def gui_smoke() -> int:
    # This runs in a separate short-lived build-check process, before paths/UI
    # imports. Never read the user's database/browser selection or native HKCU.
    from packtoworkeu.main import _self_check_write
    try:
        with tempfile.TemporaryDirectory(
            prefix='packtoworkeu-gui-check-',
            ignore_cleanup_errors=True,
        ) as temporary:
            root = Path(temporary)
            os.environ.update(HOME=str(root), USERPROFILE=str(root),
                APPDATA=str(root/'roaming'), LOCALAPPDATA=str(root/'local'),
                XDG_CONFIG_HOME=str(root/'config'), XDG_CACHE_HOME=str(root/'cache'),
                PACKTOWORKEU_DATA_DIR=str(root/'data'), PACKTOWORKEU_DB_PATH=str(root/'data/check.db'))
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from PySide6.QtCore import QSettings, QCoreApplication, QEvent
            from PySide6.QtWidgets import QApplication, QTabWidget
            QSettings.setDefaultFormat(QSettings.IniFormat)
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(root/'settings'))
            QSettings.setPath(QSettings.IniFormat, QSettings.SystemScope, str(root/'system-settings'))
            from packtoworkeu.ui.app import PacktoWorkEUApp
            from packtoworkeu.ui.tabs import assisted_ingestion
            # Override only the current named-settings consumer in this explicit
            # test process; normal application startup retains its native settings.
            assisted_ingestion.QSettings = _private_ini_settings
            from packtoworkeu.ui.async_load import AsyncLoader
            from packtoworkeu.ui.style import build_light_palette, build_qss
            class SmokeWindow(PacktoWorkEUApp):
                def _check_first_run(self):
                    # No welcome prompt, scanning or browser setup in this mode.
                    pass
            app = QApplication(['PacktoWorkEU packaging GUI check'])
            app.setStyle('Fusion')
            app.setPalette(build_light_palette())
            app.setStyleSheet(build_qss())
            window = SmokeWindow()
            window.show()
            tabs = window.findChild(QTabWidget)
            if tabs is None or tabs.count() != 8:
                raise RuntimeError('Expected all eight application tabs')
            for index in range(tabs.count()):
                tabs.setCurrentIndex(index)
                app.processEvents()
            deadline = time.monotonic() + 15
            while any(loader.busy for loader in window.findChildren(AsyncLoader)):
                app.processEvents()
                if time.monotonic() > deadline:
                    raise RuntimeError('GUI background initialization did not finish')
                time.sleep(.01)
            while window.isVisible():
                window.close()
                app.processEvents()
                if time.monotonic() > deadline:
                    raise RuntimeError('GUI could not close cleanly')
                time.sleep(.01)
            if hasattr(window, '_scan_refresh_timer') and window._scan_refresh_timer.isActive():
                window._scan_refresh_timer.stop()
            for loader in window.findChildren(AsyncLoader):
                loader.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
            del window
            gc.collect()
            _self_check_write('Eight-tab Qt GUI startup/close: OK (isolated data, no scan/browser)')
        return 0
    except Exception as exc:
        _self_check_write(f'GUI packaging check FAILED: {type(exc).__name__}: {exc}')
        _self_check_write(traceback.format_exc())
        return 1


def scan_control_probe(connection, cancel, pause, options):
    """Offline blocking worker for native-build process-control validation."""
    import os,sqlite3,time
    grouped=False
    if os.name!='nt':
        os.setsid();grouped=True
    connection.send(('ready',grouped))
    path=options['db_path']
    # sqlite3.Connection's context manager commits/rolls back but does NOT
    # close the handle. Close explicitly before the parent removes its temp DB.
    with closing(sqlite3.connect(path)) as con:
        with con:
            con.executescript("CREATE TABLE IF NOT EXISTS jobs (run_id TEXT);"
                "CREATE TABLE IF NOT EXISTS scan_log (run_id TEXT);"
                "CREATE TABLE IF NOT EXISTS scan_runs (run_id TEXT PRIMARY KEY,status TEXT,error TEXT,finished_at TEXT);")
            con.execute("INSERT OR REPLACE INTO scan_runs VALUES ('control_probe','running','',NULL)")
            if not con.execute('SELECT 1 FROM jobs').fetchone():con.execute("INSERT INTO jobs VALUES ('control_probe')")
    import multiprocessing
    leaf=multiprocessing.get_context('spawn').Process(target=scan_control_leaf)
    leaf.start()
    Path(path+'.leaf').write_text(str(leaf.pid))
    connection.send(('run_id','control_probe'))
    connection.send(('progress','[control-probe] ready'))
    # Deliberately ignore cancellation as a stuck DNS/network call would.
    time.sleep(120)


def scan_control_smoke():
    """Check spawn, pause/resume and forced stop using only temporary data."""
    from packtoworkeu.main import _self_check_write
    from packtoworkeu.application import scan_process
    from packtoworkeu.application.scan_coordinator import ScanCoordinator
    from PySide6.QtCore import QCoreApplication
    import sqlite3
    original=scan_process.run_scan_process
    try:
        scan_process.run_scan_process=scan_control_probe
        app=QCoreApplication.instance() or QCoreApplication(['scan-control-check'])
        with tempfile.TemporaryDirectory(prefix='packtoworkeu-control-') as root:
            path=str(Path(root)/'check.db')
            coordinator=ScanCoordinator(path)
            ready=[];finished=[]
            coordinator.progress.connect(lambda text:ready.append(text) if '[control-probe] ready' in text else None)
            coordinator.finished.connect(finished.append)
            for cycle in range(2):
                ready.clear();finished.clear()
                if not coordinator.start():raise RuntimeError('Could not start owned subprocess')
                deadline=time.monotonic()+15
                while not ready:
                    app.processEvents();time.sleep(.01)
                    if finished or time.monotonic()>deadline:raise RuntimeError('Scan subprocess startup failed')
                coordinator.pause()
                if not coordinator.is_paused():raise RuntimeError('Pause was not acknowledged')
                coordinator.resume()
                if coordinator.is_paused():raise RuntimeError('Resume did not clear pause')
                if cycle:coordinator.pause()  # stop must also interrupt a paused run
                before=time.monotonic();coordinator.stop()
                while coordinator.is_running() or not finished:
                    app.processEvents();time.sleep(.01)
                    if time.monotonic()-before>5:raise RuntimeError('Forced stop exceeded five seconds')
                if not finished[-1].get('cancelled'):
                    # Preserve the coordinator's underlying exception/exit status
                    # in the build log. A generic assertion hid the Windows
                    # failure mode behind a false "not cancelled" message.
                    raise RuntimeError(
                        f'Stopped worker was not classified cancelled '
                        f'(cycle={cycle + 1}, summary={finished[-1]!r})'
                    )
                leaf_pid=int(Path(path+'.leaf').read_text())
                if os.name!='nt':
                    stat=Path('/proc')/str(leaf_pid)/'stat'
                    if stat.exists() and stat.read_text().split(') ',1)[1].split()[0] not in ('Z','X'):
                        raise RuntimeError('Owned descendant survived forced stop')
                else:
                    import ctypes
                    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
                    kernel.OpenProcess.restype=ctypes.c_void_p
                    handle=kernel.OpenProcess(0x1000,False,leaf_pid)
                    if handle:
                        code=ctypes.c_ulong()
                        kernel.GetExitCodeProcess(ctypes.c_void_p(handle),ctypes.byref(code))
                        kernel.CloseHandle(ctypes.c_void_p(handle))
                        if code.value==259:raise RuntimeError('Owned descendant survived forced stop')
                # The connection context manager alone would leave this handle
                # open until function return, after TemporaryDirectory cleanup.
                with closing(sqlite3.connect(path)) as con:
                    if con.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]!=1:raise RuntimeError('Committed job was lost')
                    if con.execute('SELECT status FROM scan_runs').fetchone()[0]!='cancelled':raise RuntimeError('Checkpoint was not marked resumable')
                _self_check_write(f'Owned scan process stop: OK ({time.monotonic()-before:.2f}s; committed data retained)')
        return 0
    except Exception as exc:
        _self_check_write(f'Scan process control FAILED: {type(exc).__name__}: {exc}')
        return 1
    finally:
        scan_process.run_scan_process=original


def scan_control_leaf():
    """Owned descendant used by the process-tree packaging check."""
    time.sleep(120)
