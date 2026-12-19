"""Project selection, independent of Qt and the runtime until the chooser opens."""
import json
import os
from pathlib import Path
import shutil
import uuid

active = None
active_id = None
restart = ()
SCHEMA = "dataset-builder-project-1"
FOLDERS = ("settings", "templates/pressure", "templates/roi", "calibrations", "acquisition", "analysis", "exports", "run_records")
APP = Path(__file__).resolve().parent
ROOT = APP.parent


def account():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local/share")/"DatasetBuilder"/"Public"


def first_start(product):
    if os.getenv("DB_HOME"):
        return False
    return not any((root/"settings"/name).is_file()
                   for root in (product, account())
                   for name in ("dataset_builder.ini", "builder_config.json"))


def clean_environment():
    return {k:v for k,v in os.environ.items() if k != "DB_DEMO"}


def _root(value):
    p = Path(value).expanduser()
    if not p.is_absolute():
        raise ValueError("Choose an absolute project path.")
    p = p.resolve()
    if p.is_relative_to(ROOT):
        raise ValueError("Keep projects outside the application directory.")
    return p


def recent():
    index = account()/"recent-projects.json"
    if not index.exists():
        return []
    entries = json.loads(index.read_text(encoding="utf-8"))
    if not isinstance(entries,list) or not all(isinstance(x,str) for x in entries):
        raise ValueError("Invalid recent project list. The index has been preserved.")
    return entries[:10]


def remember(root):
    paths = [str(root), *(x for x in recent() if x != str(root))]
    folder = account()
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder/(uuid.uuid4().hex+".tmp")
    with temp.open("x", encoding="utf-8") as f:
        json.dump(paths[:10],f,ensure_ascii=False)
    os.replace(temp,folder/"recent-projects.json")


def create_project(value):
    p = _root(value)
    if not p.parent.is_dir():
        raise ValueError("Select an existing writable parent folder.")
    p.mkdir()  # never adopt an occupied or existing directory
    for name in FOLDERS:
        (p/name).mkdir(parents=True)
    with (p/"project.json").open("x",encoding="utf-8") as f:
        json.dump(dict(schema=SCHEMA, name=p.name, id=uuid.uuid4().hex), f, ensure_ascii=False, indent=2)
    return p


def open_project(value):
    p = _root(value)
    if active and Path(value).expanduser() == active and p != active:
        raise ValueError("The active project path was redirected. Reopen the correct project.")
    marker = p/"project.json"
    if not marker.is_file() or marker.resolve() != marker:
        raise ValueError(f"Missing project.json in {p}. Use the existing profile for old folders.")
    data = json.loads(marker.read_text(encoding="utf-8-sig"))
    if not isinstance(data,dict) or data.get("schema") != SCHEMA or not data.get("id"):
        raise ValueError(f"Unsupported project in {p}")
    if p == active and active_id and data["id"] != active_id:
        raise ValueError("The project volume changed. Reopen the correct project.")
    for name in FOLDERS:
        folder = p/name
        if not folder.is_dir() or folder.resolve() != folder:
            raise ValueError(f"Missing or redirected project folder: {folder}")
    return p


def project_path(value, saved_root):
    """Rebase a project-local selection only. Preserve an explicit external location."""
    if not active or not saved_root or not value:
        return value
    previous = Path(saved_root)
    path = Path(value)
    if not previous.is_absolute() or not path.is_relative_to(previous):
        return value
    rebased = active / path.relative_to(previous)
    if rebased.resolve() != rebased:
        raise ValueError("Project location redirected. Review the output or template path.")
    return str(rebased)


def choose_project(parent=None):
    from PySide6 import QtWidgets as W
    dialog = W.QDialog(parent)
    dialog.setWindowTitle("DATASET BUILDER")
    layout = W.QVBoxLayout(dialog)
    layout.setContentsMargins(24,20,24,20)
    layout.setSpacing(10)
    layout.addWidget(W.QLabel("<h2>DATASET BUILDER</h2>"))
    selection = []
    def select(mode, value=None):
        try:
            if value:
                value = open_project(value)
            selection.append((mode,value))
            dialog.accept()
        except (OSError, ValueError) as exc:
            W.QMessageBox.warning(dialog,"Project unavailable",str(exc))
    def browse(create=False):
        folder = W.QFileDialog.getExistingDirectory(dialog, "Choose parent folder" if create else "Open project")
        if not folder:
            return
        try:
            if create:
                name, accepted = W.QInputDialog.getText(dialog, "New project",
                    f"Project name · {shutil.disk_usage(folder).free/2**30:.1f} GiB free")
                if not accepted:
                    return
                name = name.strip()
                if not name or name in (".","..") or name != Path(name).name or any(c in name for c in '/\\:'):
                    raise ValueError("Enter a folder name without a path.")
                folder = create_project(Path(folder)/name)
            select("--lab",folder)
        except (ValueError,OSError) as exc:
            W.QMessageBox.warning(dialog,"Cannot open project",str(exc))
    def action(text, fn):
        button = W.QPushButton(text)
        button.setMinimumSize(300,36)
        button.clicked.connect(lambda checked=False: fn())
        layout.addWidget(button)
    action("New project", lambda: browse(True))
    action("Open project…", browse)
    try:
        history = recent()
    except (ValueError,OSError) as exc:
        history = []
        layout.addWidget(W.QLabel(str(exc)))
    if history:
        choices = W.QComboBox()
        choices.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        choices.addItem("Recent projects…")
        for path in history:
            choices.addItem(path)
        choices.activated.connect(lambda i: select("--lab",history[i-1]) if i else None)
        layout.addWidget(choices)
    action("Use existing profile", lambda: select("--lab"))
    action("Simulation demo", lambda: select("--demo"))
    action("Analyze a recording", lambda: select("--offline"))
    dialog.exec()
    return selection[0] if selection else None
