"""One-time Windows setup. Never install into the base interpreter or launch the game."""

import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import venv


ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".journey-venv"
REQUIREMENTS = ROOT / "requirements.txt"
READY = ENV / "installed-requirements.txt"
PROBE = """\
import sys, tkinter, numpy, psutil, winocr
from PIL import ImageTk
from winrt.windows.globalization import Language
from winrt.windows.media.ocr import OcrEngine
tkinter.Tcl().call('info', 'patchlevel')
if OcrEngine.try_create_from_language(Language('ko-KR')) is None:
    sys.exit('Windows 한국어 OCR이 필요합니다. README.md의 한국어 OCR 설치 안내를 확인하세요.')
"""


def install() -> None:
    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 14)
            or sysconfig.get_platform() != "win-amd64"
            or sysconfig.get_config_var("Py_GIL_DISABLED") in (1, "1")):
        raise RuntimeError("Windows x64용 일반 CPython 3.14가 필요합니다. ARM64·32비트·자유 스레드 빌드는 지원하지 않습니다.")
    try:
        import tkinter
    except ImportError as error:
        raise RuntimeError("Python 설치 프로그램에서 Tcl/Tk를 추가한 뒤 다시 시도하세요.") from error
    try:
        tkinter.Tcl().call("info", "patchlevel")
    except tkinter.TclError as error:
        raise RuntimeError(f"Tcl/Tk를 초기화할 수 없습니다. Python 설치를 복구하세요: {error}") from error
    if not (ROOT / "sub-tools/journey/support/journey_live_panel.py").is_file():
        raise RuntimeError("먼저 배포 ZIP 전체를 새 폴더에 풀고 그 안의 install.cmd를 실행하세요.")
    lock = REQUIREMENTS.read_bytes()
    if ENV.is_symlink() or ENV.is_junction():
        raise RuntimeError("연결된 폴더에는 가상환경을 설치하지 않습니다. 새 폴더를 사용하세요.")
    ENV.mkdir(exist_ok=True)
    owner = ENV / ".managed-by-journey-support"
    if not owner.is_file() or owner.is_symlink():
        if any(ENV.iterdir()):
            raise RuntimeError("기존 .journey-venv의 소유자를 확인할 수 없습니다. 파일을 지우지 말고 새 폴더를 사용하세요.")
        owner.touch(exist_ok=False)

    # Venv launchers contain paths, so create at the final location, not in a
    # temporary folder to be moved. Only the installer writes the ready record.
    complete = READY.is_file()
    READY.unlink(missing_ok=True)
    venv.EnvBuilder().create(ENV)
    python = ENV / "Scripts/python.exe"
    # Run the base pip against the specific venv. An interrupted install cannot
    # corrupt the installer itself. Overlay partial wheels if no install finished.
    pip = [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
           "--no-input", "--python", str(python), "--require-virtualenv"]
    # pip's --python dispatch starts a child interpreter. Don't let inherited
    # Python paths or system-wide pip target/prefix settings redirect the install.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "_PYTHON", "PIP_", "_PIP_"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    subprocess.run([*pip, "install", "--index-url", "https://pypi.org/simple", "--only-binary=:all:",
                    "--no-deps", "--force-reinstall" if complete else "--ignore-installed",
                    "-r", str(REQUIREMENTS)], check=True, env=env)
    subprocess.run([*pip, "check"], check=True, env=env)
    subprocess.run([str(python), "-I", "-X", "utf8", "-c", PROBE], check=True)
    READY.write_bytes(lock)
    print("설치가 끝났습니다. launch-journey-support.cmd로 여정 서포트를 여세요.")


if __name__ == "__main__":
    try:
        install()
    except subprocess.CalledProcessError as error:
        sys.exit(f"설치를 마치지 못했습니다(종료 코드 {error.returncode}). 위 오류를 해결한 뒤 install.cmd를 다시 실행하세요.")
    except (OSError, RuntimeError) as error:
        sys.exit(f"설치하지 못했습니다: {error}\n원인을 해결한 뒤 install.cmd를 다시 실행하세요.")
