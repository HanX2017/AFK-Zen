"""Build a clean, relocatable Windows x64 folder and ZIP using an allowlist."""
import hashlib
import importlib.metadata
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = 'AFK-Zen-Portable-win-x64'


def copy_tree(source, destination):
    shutil.copytree(source, destination, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))


def build():
    if sys.platform != 'win32' or sys.maxsize <= 2**32:
        raise SystemExit('Build on 64-bit Windows with Python 3.11.')
    # PyInstaller may replace its own previous build. Paths are fixed below ROOT.
    build_root, dist_root = ROOT / 'build', ROOT / 'dist'
    for path in (build_root, dist_root):
        if not path.resolve().is_relative_to(ROOT) or path.resolve() == ROOT:
            raise SystemExit('Unsafe build path')
        path.mkdir(exist_ok=True)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
                    '--onedir', '--console', '--noupx', '--name', 'AFK-Zen',
                    '--collect-all', 'playwright', '--hidden-import', 'tkinter',
                    '--hidden-import', 'tkinter.ttk', '--hidden-import', 'tkinter.messagebox',
                    '--distpath', str(build_root / 'frozen'), '--workpath', str(build_root / 'pyinstaller'),
                    '--specpath', str(build_root), str(ROOT / 'app.py')], cwd=ROOT, check=True)
    output = dist_root / NAME
    if output.exists():
        if output.resolve().parent != dist_root.resolve():
            raise SystemExit('Unsafe output path')
        shutil.rmtree(output)
    copy_tree(build_root / 'frozen' / 'AFK-Zen', output)
    for name in ('start.cmd', 'start.vbs', 'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(ROOT / name, output / name)
    # config.json is deliberately absent: the app initializes public defaults.
    licenses = output / 'licenses'
    licenses.mkdir(exist_ok=True)
    base = Path(sys.base_prefix)
    shutil.copy2(base / 'LICENSE.txt', licenses / 'CPython-LICENSE.txt')
    for file in (base / 'tcl').rglob('*'):
        if file.is_file() and file.name.lower() in ('license.terms', 'license.txt'):
            shutil.copy2(file, licenses / ('TclTk-' + file.parent.name + '-' + file.name))
    for name in ('greenlet', 'playwright', 'pyinstaller'):
        distribution = importlib.metadata.distribution(name)
        for relative in distribution.files or []:
            if 'dist-info' in str(relative) and any(x in relative.name.lower() for x in ('license', 'copying')):
                source = Path(distribution.locate_file(relative))
                if source.is_file():
                    shutil.copy2(source, licenses / (name + '-' + source.name))
    manifest = {
        'platform': 'Windows x64', 'python': sys.version.split()[0],
        'packages': {name: importlib.metadata.version(name) for name in ('playwright', 'greenlet', 'pyinstaller')},
        'browser': 'Installed Google Chrome, falling back to Microsoft Edge',
        'files': {}
    }
    forbidden = {'.session', '.control', '.venv', '.build-env', 'logs', 'reports', 'backups', '__pycache__'}
    for file in sorted(output.rglob('*')):
        if not file.is_file():
            continue
        relative = file.relative_to(output)
        if forbidden.intersection(relative.parts) or file.name in ('config.json', '.profile.lock'):
            raise SystemExit('Private/runtime data in package: ' + str(relative))
        if file.stat().st_size >= 100 * 1024 * 1024:
            raise SystemExit('File exceeds GitHub 100 MiB limit: ' + str(relative))
        manifest['files'][relative.as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
    (output / 'BUILD-MANIFEST.json').write_text(json.dumps(manifest, indent=2), encoding='utf8')
    archive = dist_root / (NAME + '.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for file in sorted(output.rglob('*')):
            if file.is_file():
                z.write(file, Path(NAME) / file.relative_to(output))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n', encoding='ascii')
    print(json.dumps({'zip': str(archive), 'bytes': archive.stat().st_size, 'sha256': digest}), flush=True)


if __name__ == '__main__':
    build()
