"""Child of verify.py, always started in a fresh software test directory."""
import json, os, sys, unittest, subprocess, hashlib
from pathlib import Path
from importlib import metadata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WORK = Path.cwd()
sys.path[:0] = [str(HERE),str(ROOT/"app")]


def smoke(*args, scale="1"):
    env = dict(os.environ,QT_SCALE_FACTOR=scale)
    subprocess.run([sys.executable,"-I","-B","-X","utf8",str(HERE/"launch.py"),*args],env=env,check=True,timeout=45)


def quick():
    pins={}
    for row in (ROOT/"requirements/base-win-py311.txt").read_text().splitlines():
        if not row.strip():continue
        key,value=row.split()[0].split("==")
        pins[key]=metadata.version(key)
        assert pins[key]==value,(key,pins[key],value)
    from runtime_module.deployment import select_vision, VISION_PRESETS
    from vision_module.recipes.loader import get_default_recipe_loader
    from config.application_paths import STATE_ROOT
    assert STATE_ROOT==WORK/"state"
    loader=get_default_recipe_loader()
    for family in VISION_PRESETS:
        select_vision(family)
    import db_projects as p
    root=ROOT/"app/vision_module/recipes"
    aliases=json.loads((root/"aliases.json").read_text(encoding="utf-8-sig"))["aliases"]
    for name, target in aliases.items():
        assert (root/"catalog"/(target+".json")).is_file(), name
    assert set(VISION_PRESETS)=={"hough","ellipse","otsu","components","watershed","legacy"}
    first=p.create_project(WORK/"用户 A")
    second=p.create_project(WORK/"项目 B")
    p.remember(first)
    p.remember(second)
    assert p.recent()==[str(second),str(first)]
    assert p.open_project(first)==first
    try:p.create_project(first)
    except FileExistsError:pass
    else:raise AssertionError("An existing project was overwritten")
    from unittest.mock import patch
    from ui_module import project_controls
    from runtime_module.prepare_configuration import PrepareConfigurationSession
    from runtime_module.storage_protection import atomic_document
    from runtime_module.deployment import package_status
    marker = first/"project.json"
    assert package_status("missing-package-for-db-check") == "Not installed"
    with patch.object(project_controls.metadata,"version",return_value="private/path"), \
         patch.object(p,"active",first), patch.object(p,"active_id",json.loads(marker.read_bytes())["id"]):
        safe = json.loads(project_controls.public_report("private/path",{"private/path":True}))
        assert "private" not in str(safe) and safe["issue"]==safe["operation"]=="Other"
        old = WORK/"former"
        cfg=first/"settings/test.json"
        cfg.write_text(json.dumps({"last_prepare_configuration":{
            "project_base":str(old), "output_root":str(old/"acquisition")}}))
        assert PrepareConfigurationSession.from_config(cfg).draft.output_root==str(first/"acquisition")
        external = WORK/"outside"
        assert p.project_path(str(external),old)==str(external)
        with patch.object(p,"_root",return_value=second):
            try:p.open_project(first)
            except ValueError:pass
            else:raise AssertionError("Redirected project accepted")
        with patch.object(p,"active_id","invalid"):
            try:atomic_document(first/"settings/forbidden.json",{})
            except OSError:pass
            else:raise AssertionError("Invalid project accepted")
            assert not (first/"settings/forbidden.json").exists()
        for arg in ("--settings-r","--req"):
            result=subprocess.run([sys.executable,"-I","-B",str(ROOT/"main.py"),"--project",str(first),arg,str(second)],
                                  timeout=15,capture_output=True)
            assert result.returncode==2,result.stderr
    smoke("--projects","--vision","hough")
    smoke("--demo",scale="1.25")
    smoke("--project",str(first),"--lab")
    smoke("--project",str(first),"--offline",scale="1.5")
    smoke("--project",str(second),"--offline",scale="2")
    return dict(versions=pins,presets=list(VISION_PRESETS),aliases=len(aliases),projects=2,protections=["conflicts","redirect","rebase","identity","privacy"],scales=[1.25,1.5,2])


def check(stage):
    if stage=="quick":return quick()
    import session
    if stage=="replay":
        from replay import Replay
        suite=unittest.defaultTestLoader.loadTestsFromTestCase(Replay)
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        assert result.testsRun>=2 and result.wasSuccessful()
        replay=json.loads((WORK/"replay.json").read_bytes())
        return dict(reference_events=len(replay["events"]),frames=replay["frames"],
                    input_sha256=replay["sha256"],offline=session.sample_result(WORK))
    duration,stream,sequence,faults={
        "template":(10,"dual",True,False),
        "ui":(8,"ui",False,False),
        "recovery":(10,"dual",False,True),
        "continuous":(60,"dual",False,False)}[stage]
    return session.drive(ROOT,WORK,duration,stream,sequence,faults)


if __name__=="__main__":
    if (not __debug__ or Path(os.environ.get("DB_HOME",""))!=WORK/"state" or
            os.environ.get("QT_QPA_PLATFORM")!="offscreen" or list(WORK.iterdir())):
        raise SystemExit("Use verify.py in an isolated test session")
    with (WORK/"outcome.json").open("x",encoding="utf8") as report:
        json.dump(check(sys.argv[1]),report,ensure_ascii=False)
