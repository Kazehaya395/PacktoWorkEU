"""Offline first-party import and source consistency check for native builds."""
from __future__ import annotations
import hashlib
import importlib
import json
from pathlib import Path
import sys


def check_runtime():
    package=Path(__file__).resolve().parents[1]
    manifest=json.loads((package/'data/runtime_modules.json').read_text(encoding='utf-8'))
    errors=[];loaded={}
    # Check every scanner import, including imports inside detail-read functions.
    for target,symbol in manifest['scanner_imports']:
        try:
            module=loaded.setdefault(target,importlib.import_module(target))
            if not hasattr(module,symbol):
                # `from package import submodule` can legitimately name a module.
                importlib.import_module(target+'.'+symbol)
        except Exception as exc:
            errors.append(f'{target}:{symbol}: {type(exc).__name__}: {exc}')
    for name,entry in manifest['modules'].items():
        if not name.startswith('packtoworkeu.scanning.'):
            continue
        try:importlib.import_module(name)
        except Exception as exc:errors.append(f'{name}: {type(exc).__name__}: {exc}')
    # Source modules may be external files in a frozen payload. If present, their
    # bytes must agree with the manifest generated for this build, not an overlay.
    for name,entry in manifest['modules'].items():
        path=package.parent/entry['path']
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()!=entry['sha256']:
            errors.append(f'{name}: source differs from build manifest')
        elif not getattr(sys,'frozen',False) and not path.is_file():
            errors.append(f'{name}: missing source file')
    return list(dict.fromkeys(errors))


def _close_temp_file_handlers(temp_root):
    """Close only file handlers rooted in the disposable runtime-check tree.

    On Windows an open FileHandler prevents TemporaryDirectory from removing
    its log file. ATS imports configure a file log under the temporary data
    directory, so close/remove that handler before the temporary tree exits;
    leave unrelated application/test logging handlers untouched.
    """
    import logging
    import os

    root = os.path.normcase(os.path.realpath(os.fspath(temp_root)))
    loggers = [logging.getLogger()]
    loggers.extend(
        item for item in logging.root.manager.loggerDict.values()
        if isinstance(item, logging.Logger)
    )
    owners = {}
    for logger in loggers:
        for handler in tuple(logger.handlers):
            filename = getattr(handler, "baseFilename", None)
            if not filename:
                continue
            try:
                path = os.path.normcase(os.path.realpath(filename))
                if os.path.commonpath((root, path)) != root:
                    continue
            except (OSError, ValueError):
                continue
            owners.setdefault(handler, []).append(logger)

    for handler, attached_loggers in owners.items():
        for logger in attached_loggers:
            logger.removeHandler(handler)
        try:
            handler.flush()
        except Exception:
            pass
        try:
            handler.close()
        except Exception:
            pass


def isolated_check(write=print):
    """Run only as a short-lived build command; do not touch personal app data."""
    import os,tempfile
    with tempfile.TemporaryDirectory(prefix='packtoworkeu-runtime-') as directory:
        root=Path(directory)
        os.environ.update(PACKTOWORKEU_DATA_DIR=str(root/'data'),
            PACKTOWORKEU_DB_PATH=str(root/'data/check.db'))
        try:
            try:errors=check_runtime()
            except Exception as exc:errors=[f'{type(exc).__name__}: {exc}']
            for error in errors:write('Runtime integrity FAILED: '+error)
            if not errors:write('Runtime module integrity: OK (offline)')
            return 1 if errors else 0
        finally:
            _close_temp_file_handlers(root)
