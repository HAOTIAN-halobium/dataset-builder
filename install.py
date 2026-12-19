"""Create (or repair) a dedicated environment, never modify the invoking Python."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent
DEFAULT = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'DatasetBuilder' / 'env-public-py311'
MARKER = '.db-public-environment'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env', type=Path, default=DEFAULT, help='new private virtual environment')
    parser.add_argument('--wheels', type=Path, help='trusted offline wheel directory')
    parser.add_argument('--check', action='store_true', help='verify an existing installation only')
    parser.add_argument('--repair', action='store_true', help='reinstall the pinned packages')
    args = parser.parse_args()
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 11) or sys.maxsize <= 2**32:
        parser.error('Use 64-bit CPython 3.11 for Windows.')
    env = args.env.expanduser().resolve()
    if env.is_relative_to(ROOT / 'app') or env == Path(sys.base_prefix).resolve():
        parser.error('Choose a dedicated environment outside app/ and the base Python.')
    exe = env / 'Scripts/python.exe'
    marker = env / MARKER
    if env.exists() and not marker.is_file():
        parser.error('This location is already in use. Choose an unused --env directory.')
    if not args.check:
        if args.wheels and not args.wheels.is_dir():
            parser.error('Offline wheel directory is missing.')
        if not env.exists():
            env.mkdir(parents=True)
            marker.write_text('DATASET BUILDER CPython 3.11\n', encoding='ascii')
        if not exe.exists() or args.repair:
            venv.EnvBuilder(with_pip=True, symlinks=False).create(env)
    if not exe.is_file():
        parser.error('Environment incomplete. Run install.py --repair.')
    isolated = [str(exe), '-I', '-B']
    subprocess.run([*isolated, '-c',
        'import sys,site,pathlib; assert sys.prefix != sys.base_prefix and not site.ENABLE_USER_SITE; '
        'assert pathlib.Path(sys.prefix).resolve()==pathlib.Path(sys.argv[1])', str(env)], check=True)
    pip = [*isolated, '-m', 'pip', '--isolated', '--disable-pip-version-check']
    if not args.check:
        source = (['--no-index', '--find-links', str(args.wheels.resolve())] if args.wheels
                  else ['--index-url', 'https://pypi.org/simple'])
        subprocess.run([*pip, 'install', *source, '--only-binary=:all:', '--no-cache-dir', '--require-hashes',
                        *(['--force-reinstall'] if args.repair else []),
                        '-r', str(ROOT / 'requirements/base-win-py311.txt')], check=True)
    subprocess.run([*pip, 'check'], check=True)
    subprocess.run([*isolated, '-c',
        'import cv2,numpy,psutil,shiboken6,sys,pathlib,importlib.metadata as md; '
        'from PySide6 import QtCore,QtGui,QtWidgets; '
        'pins=[x.split()[0].split("==") for x in pathlib.Path(sys.argv[1]).read_text().splitlines() if x]; '
        'assert all(md.version(p)==v for p,v in pins), "Version mismatch. Use --repair."',
        str(ROOT / 'requirements/base-win-py311.txt')], check=True)
    print('Verified. Start from this installation with:')
    print(subprocess.list2cmdline([str(exe), '-I', '-B', str(ROOT / 'main.py')]))


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f'Installation failed: {error}\nCheck access, Python and packages. Retry with --repair.')
