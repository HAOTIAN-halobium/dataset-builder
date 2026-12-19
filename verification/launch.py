import sys,runpy
from pathlib import Path
from PySide6 import QtWidgets,QtCore
entry=Path(__file__).resolve().parents[1]/"main.py"
qt = QtWidgets.QApplication([])
timer = QtCore.QTimer()
confirmed = []
checked = []
demo_choice = "--projects" in sys.argv
def inspect_window():
    for window in qt.topLevelWidgets():
        if window.objectName() != "dbProductionFrontend" or not window.isVisible():
            continue
        expected = "offline" if "--offline" in sys.argv else "prepare"
        assert window.route_id_at(window.navigation.currentRow()) == expected
        assert len(window.theme_actions) == 2
        for theme in window.theme_actions:
            assert window.set_theme(theme, remember=False)
            assert window.theme_key == theme
        if demo_choice:
            assert window.prepare_page.camera_adapter.adapter.currentData()=="synthetic"
            assert not window.prepare_page.camera_adapter.adapter.isEnabled()
        checked.append(expected)
        return
def reply():
    if not checked:
        inspect_window()
    box = qt.activeModalWidget()
    if demo_choice and isinstance(box,QtWidgets.QDialog) and box.windowTitle()=="DATASET BUILDER":
        buttons=[b for b in box.findChildren(QtWidgets.QPushButton) if b.text()=="Simulation demo"]
        if buttons:
            buttons[0].click()
            return
    if isinstance(box,QtWidgets.QMessageBox):
        if box.windowTitle() == "Exit Dataset Builder":
            confirmed.append(True)
            box.button(QtWidgets.QMessageBox.StandardButton.Yes).click()
        else:
            print(box.windowTitle(),box.text(), file=sys.stderr,flush=True)
            box.reject()
timer.timeout.connect(reply)
timer.start(60)

sys.argv = [str(entry),*sys.argv[1:],"--smoke-test-ms","800"]
try:
    runpy.run_path(str(entry),run_name="__main__")
except SystemExit as ex:
    assert ex.code == 0 and confirmed and checked, (ex.code,confirmed,checked)
else:
    raise AssertionError("Launcher did not exit normally")
