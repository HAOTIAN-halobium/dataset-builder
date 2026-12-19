"""Isolated software-only checks. Summary survives deletion of each private test tree."""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHECKS = ROOT/"verification"
sys.path.insert(0,str(CHECKS))
from artifacts import BASE, isolated, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for option in ("quick","standard","full"):
        modes.add_argument("--"+option, dest="level", action="store_const", const=option)
    level = parser.parse_args().level or "quick"
    if not __debug__:
        parser.error("Run with assertions enabled")
    (BASE/"runs").mkdir(parents=True,exist_ok=True)
    stages = ["quick"]
    if level != "quick":
        stages.extend(["replay","template"])
    if level == "full":
        stages.extend(["ui","recovery","continuous"])
    with isolated("runs",level+"_"+str(time.time_ns())) as run:
        print(run.report,flush=True)
        checks = {}
        for stage in stages:
            work = run.work/stage
            work.mkdir()
            env = {k:v for k,v in os.environ.items() if not k.startswith(
                     ("DB_","DATASET_BUILDER_","PYTHON","QT_","QML_","OPENCV_"))}
            env.update(QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(work/"account"),
                       APPDATA=str(work/"roaming"), DB_HOME=str(work/"state"))
            started = time.monotonic()
            print("Checking",stage,flush=True)
            proc = subprocess.run([sys.executable,"-I","-B","-X","utf8",str(CHECKS/"worker.py"),stage],
                                   cwd=work,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            record = work/"outcome.json"
            item = {"exit":proc.returncode,"seconds":round(time.monotonic()-started,3)}
            checks[stage] = item
            if proc.returncode or not record.is_file():
                item["failure"] = proc.stdout.decode("utf8","replace")[-3500:] or "Worker failed without summary"
                print(item["failure"],file=sys.stderr)
                break
            item["measurements"] = json.loads(record.read_text(encoding="utf8"))
            if not item["measurements"]:
                item["failure"] = "Empty result"
                break
        passed = len(checks)==len(stages) and not any("failure" in x for x in checks.values())
        write_json(run.report/"summary.json",dict(level=level,passed=passed,checks=checks,
                   not_run=[k for k in stages if k not in checks]))
        run.finish(passed,["summary.json"],level=level)
    print("PASS" if passed else "FAIL",run.report)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
