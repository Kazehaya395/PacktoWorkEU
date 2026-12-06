"""Owned scan subprocess, IPC and bounded process-tree termination."""
from __future__ import annotations
from contextlib import closing
import os
import re
import signal
import sqlite3
import subprocess
import threading


def run_scan_process(connection, cancel, pause, options):
    isolated_group = False
    if os.name != 'nt':
        try:
            os.setsid()
            isolated_group = True
        except OSError:
            pass
    connection.send(('ready', isolated_group))
    lock = threading.Lock()
    def send(kind, value):
        with lock:
            try:connection.send((kind,value))
            except (BrokenPipeError,EOFError,OSError):
                # Parent exited: never leave an unattended browser scan alive.
                os._exit(1)
    def progress(message):
        text=str(message)
        match=re.search(r'\bScan (\d{8}T\d{6}(?:_[a-f0-9]+)?) started:',text)
        if match:send('run_id',match[1])
        send('progress',text)
    try:
        from packtoworkeu.scanning.pipeline import run_scan
        result=run_scan(cancel_event=cancel,pause_event=pause,progress=progress,**options)
        send('summary',result)
    except BaseException as exc:
        send('summary',dict(run_id='',status='error',cancelled=False,ingested=0,
             duplicates=0,log_rows=0,artifacts={},errors=[f'{type(exc).__name__}: {exc}']))
    finally:
        connection.close()


def terminate_tree(process, isolated_group=False):
    """No waits for HTTP, DNS, executor joins or browser shutdown handlers."""
    if process is None or process.pid is None:return
    pid=process.pid
    if os.name=='nt':
        try:
            subprocess.run(['taskkill','/PID',str(pid),'/T','/F'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=3)
        except (OSError,subprocess.TimeoutExpired):pass
    else:
        try:
            # Only groups established by this owned child are eligible.
            if isolated_group or os.getpgid(pid)==pid:os.killpg(pid,signal.SIGKILL)
            else:process.kill()
        except (ProcessLookupError,OSError):pass
    if process.is_alive():
        try:process.kill()
        except (ProcessLookupError,OSError):pass


def interrupted_summary(db_path, run_id, method, cancelled=True, exitcode=None):
    summary=dict(run_id=run_id or '',method=method,status='cancelled' if cancelled else 'error',
        cancelled=cancelled,ingested=0,duplicates=0,log_rows=0,artifacts={},errors=[])
    if not cancelled:summary['errors']=[f'Scan subprocess exited unexpectedly ({exitcode})']
    if not run_id:return summary
    try:
        if db_path is None:
            from packtoworkeu.db.database import DB_PATH
            db_path=DB_PATH
        # Do not put a 30-second database busy wait on the stop acknowledgement.
        with closing(sqlite3.connect(str(db_path),timeout=1)) as con:
            with con:
                summary['ingested']=con.execute('SELECT COUNT(*) FROM jobs WHERE run_id=?',(run_id,)).fetchone()[0]
                summary['log_rows']=con.execute('SELECT COUNT(*) FROM scan_log WHERE run_id=?',(run_id,)).fetchone()[0]
                con.execute("UPDATE scan_runs SET status=?,finished_at=CURRENT_TIMESTAMP, "
                    "error=CASE WHEN error IS NULL OR error='' THEN ? ELSE error || '; ' || ? END "
                    "WHERE run_id=? AND status='running'",
                    (summary['status'],'scan worker interrupted','scan worker interrupted',run_id))
    except sqlite3.Error as exc:
        # A still-running persisted run remains discoverable by checkpoint recovery.
        summary['errors'].append(f'Checkpoint status update deferred: {exc}')
    return summary
