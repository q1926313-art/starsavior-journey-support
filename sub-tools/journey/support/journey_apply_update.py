"""Apply an extracted, verified release once the panel exits, then reopen the supporter.

Started by journey_update.launch_installer from the new release's own copy, under the
base interpreter (standard library only). Never touches the game or the private files
of a development checkout beyond those the release ships.
"""
from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

PACKAGE = Path(__file__).resolve().parents[3]
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0


def wait_for_exit(pid: int, timeout: float = 60.0) -> None:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        return  # Already exited.
    try:
        if kernel.WaitForSingleObject(handle, int(timeout * 1000)) != _WAIT_OBJECT_0:
            raise RuntimeError('서포터가 종료되지 않았습니다. 서포터 창을 모두 닫고 다시 업데이트하세요.')
    finally:
        kernel.CloseHandle(handle)


def destinations(package: Path, root: Path) -> list[tuple[Path, Path]]:
    """Map each release file into the install. A development install keeps the public
    wrappers in distribution/ and its own launcher at the root."""
    if not (root / 'sub-tools/journey/support/journey_live_panel.py').is_file():
        raise RuntimeError(f'여정 서포트 설치 폴더가 아닙니다: {root}')
    development = (root / 'distribution/build_release.py').is_file() and not (root / 'install.cmd').exists()
    pairs = []
    for source in sorted(package.rglob('*')):
        if source.is_file():
            relative = source.relative_to(package)
            base = root / 'distribution' if development and relative.parts[0] != 'sub-tools' else root
            pairs.append((source, base / relative))
    return pairs


def _replace(source: Path, target: Path) -> None:
    # Antivirus or a closing process may briefly hold the old file.
    for attempt in range(40):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.25)


def apply(package: Path, root: Path) -> None:
    pairs = destinations(package, root)
    staged = []
    try:
        # Copy everything beside its target first so a failed copy changes nothing.
        for source, target in pairs:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.update-tmp')
            shutil.copyfile(source, temporary)
            staged.append((temporary, target))
        for temporary, target in staged:
            _replace(temporary, target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)


def needs_setup(root: Path) -> bool:
    """Only a release install owns .journey-venv; rerun its installer when the pinned packages changed."""
    if not (root / 'install.py').is_file():
        return False
    ready = root / '.journey-venv/installed-requirements.txt'
    return not ready.is_file() or ready.read_bytes() != (root / 'requirements.txt').read_bytes()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    os.chdir(root)
    print(f'여정 서포트를 {PACKAGE.name.rsplit("-", 1)[-1]}(으)로 업데이트하고 있어요…')
    try:
        wait_for_exit(args.pid)
        apply(PACKAGE, root)
        if needs_setup(root):
            print('필요한 패키지가 바뀌어 install.py를 실행해요.')
            subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(root / 'install.py')], check=True)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f'\n업데이트하지 못했습니다: {error}')
        print('서포터 창을 닫은 뒤 설정의 업데이트를 다시 시도하거나, 배포 ZIP을 새 폴더에 풀어 설치하세요.')
        input('Enter를 누르면 창을 닫습니다.')
        sys.exit(1)
    finally:
        if PACKAGE.parent.name.startswith('journey-update-'):
            shutil.rmtree(PACKAGE.parent, ignore_errors=True)
    print('업데이트를 마쳤어요. 서포터를 다시 엽니다.')
    subprocess.Popen(['cmd.exe', '/d', '/c', str(root / 'launch-journey-support.cmd')], cwd=root)


if __name__ == '__main__':
    main()
