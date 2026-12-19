"""DATASET BUILDER desktop launcher. Select storage before importing the runtime."""
from pathlib import Path
import os
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app"))
sys.dont_write_bytecode = True


def main(argv=None):
    import argparse
    import db_projects as projects
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--projects", action="store_true")
    group.add_argument("--project", type=Path)
    options, args = parser.parse_known_args(args)
    if (options.project or options.projects) and (any(x.split("=")[0] in
            ("--settings-root", "--request", "--demo", "--welcome") for x in args)
            or os.environ.get("DB_DEMO") == "1"):
        parser.error("Choose a project or an independent profile, never both.")
    if options.projects and any(x.split("=")[0] in ("--lab", "--offline", "--plan", "--provider-mode") for x in args):
        parser.error("Choose the startup mode in Projects, or pass --project with a mode.")
    qt = None
    root = options.project
    if options.projects or (not args and not root and projects.first_start(ROOT)
                            and os.environ.get("DB_DEMO") != "1"):
        from PySide6 import QtWidgets
        qt = QtWidgets.QApplication.instance() or QtWidgets.QApplication([str(ROOT/"main.py")])
        choice = projects.choose_project()
        if not choice:
            return 0
        mode, root = choice
        args.append(mode)
    if root:
        try:
            root = projects.open_project(root)
        except (ValueError, OSError) as exc:
            parser.error(f"{exc} Restore the project location or use --projects.")
        projects.active = root
        import json
        projects.active_id = json.loads((root/"project.json").read_text(encoding="utf-8-sig"))["id"]
        if not any(x.split("=")[0] in ("--lab","--offline","--plan","--provider-mode") for x in args):
            args.append("--lab")
    from config.application_paths import CACHE_ROOT
    sys.pycache_prefix = str(CACHE_ROOT / "pycache")
    from application_module.desktop_entry import main as launch
    result = launch(args)
    if result == 0 and projects.restart and argv is None:
        import subprocess
        subprocess.Popen([sys.executable, "-I", "-B", str(ROOT / "main.py"), *projects.restart],
                         cwd=ROOT, env=projects.clean_environment())
    return result


if __name__ == "__main__":
    raise SystemExit(main())
