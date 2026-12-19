"""Lifetime of ONE new, device-free test workspace. Never sweep an existing run."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import traceback

BASE = (Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local/share")/"DatasetBuilder/verification").resolve()


def _identity(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024
            or not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path):
        raise ValueError(f"Unsafe test directory: {path}")
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)


def _inventory(folder):
    files, size = 0, 0
    with os.scandir(folder) as entries:
        for entry in entries:
            # On Windows DirEntry.stat reports zero links even for ordinary files.
            info = os.lstat(entry.path)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                raise ValueError(f"Linked test output: {entry.path}")
            if stat.S_ISDIR(info.st_mode):
                count, length = _inventory(entry.path)
                files += count
                size += length
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                files += 1
                size += info.st_size
            else:
                raise ValueError(f"Shared or special file: {entry.path}")
    return files, size


def write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode("utf8")
    with path.open("xb") as stream:
        stream.write(data)
    if path.read_bytes() != data:
        raise OSError(f"Report verification failed: {path}")


def compact_log(path):
    """Keep startup context and the final traceback without retaining a full trace."""
    if path.stat().st_size > 65536:
        with path.open("rb") as stream:
            head = stream.read(16000)
            stream.seek(-48000, os.SEEK_END)
            tail = stream.read()
        path.write_bytes(head + b"\n... output shortened ...\n" + tail)


class _TestRun:
    def __init__(self, group, name):
        if not __debug__ or group not in ("runs", "units", "history") or not name.isidentifier():
            raise ValueError("Use a fresh test identifier and enable assertions")
        if group == "history" and not name.startswith("checks_"):
            raise ValueError(name)
        parent = BASE / group
        _identity(parent)
        self.report = parent / name
        self.report.mkdir(exist_ok=False)
        self.work = Path(tempfile.mkdtemp(prefix="tmp_", dir=self.report))
        self._owned = {p: _identity(p) for p in (parent, self.report, self.work)}
        self._args = list(sys.argv)
        self._started = time.monotonic()
        self._proof = None

    def _check(self):
        if (self.work.parent != self.report or self.work not in self._owned
                or self.report not in self._owned
                or any(_identity(p) != uid for p, uid in self._owned.items())):
            raise ValueError("Test directory was replaced")

    def finish(self, passed, results, **details):
        """Call only after writers have stopped and the outcome has been checked."""
        self._check()
        if not results or type(passed) is not bool:
            raise ValueError("Missing test outcome")
        digests = {}
        for name in results:
            path = self.report / name
            if (path.parent != self.report or path.resolve(strict=True) != path
                    or not path.is_file() or not path.stat().st_size):
                raise ValueError(f"Missing or invalid report: {name}")
            digests[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        proof = dict(
            passed=passed, command=self._args, python=sys.version,
            seconds=round(time.monotonic()-self._started, 3),
            reports=digests, details=details)
        write_json(self.report / "verification.json", proof)
        self._proof = proof

    def _clean(self):
        import shutil
        self._check()
        if self._proof is None or json.loads((self.report / "verification.json").read_bytes()) != self._proof:
            raise RuntimeError("No verified outcome")
        for name, digest in self._proof["reports"].items():
            path = self.report / name
            if path.resolve(strict=True) != path or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Report changed before cleanup: {path}")
        files, size = _inventory(self.work)
        self._check()
        shutil.rmtree(self.work)
        write_json(self.report / "cleanup.json", dict(files=files, logical_bytes=size, cleaned=True))


@contextmanager
def isolated(group, name):
    """Never derive deletion targets from results, CLI paths, or historical records."""
    run = _TestRun(group, name)
    prior = Path.cwd()
    try:
        yield run
        os.chdir(prior)
        run._clean()
    except BaseException:
        os.chdir(prior)
        print(f"Test or cleanup incomplete. Inspect {run.report}", file=sys.stderr)
        try:
            run._check()
            write_json(run.report / "incomplete.json", dict(
                command=run._args, temporary=str(run.work), error=traceback.format_exc()[-12000:]))
        except (OSError, ValueError) as exc:
            print(f"Could not persist diagnostic: {exc}", file=sys.stderr)
        raise
