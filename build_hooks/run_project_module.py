"""Run a project module from the source checkout under isolated Python.

Windows builds intentionally invoke the venv interpreter with ``-I`` to avoid
user-site/PYTHONPATH contamination. Isolated mode also excludes the current
working directory, so ``python -I -m packtoworkeu.main`` cannot see this source
tree unless it is installed. This runner adds only the repository root, then
uses runpy to preserve normal ``-m`` module semantics and argument forwarding.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise SystemExit("Usage: run_project_module.py MODULE [ARGS ...]")

    module_name, *module_args = args
    project_root = str(PROJECT_ROOT)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    # Match ``python -m MODULE ...``: the module name occupies argv[0], and
    # SystemExit from the target module (including its CLI status) propagates.
    sys.argv = [module_name, *module_args]
    runpy.run_module(module_name, run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
