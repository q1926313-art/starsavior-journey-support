"""Stage a runnable source tree and reproducible Windows ZIP; no game or network access."""

import argparse
import ast
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile, ZipInfo


HERE = Path(__file__).resolve().parent
SUPPORT = Path("sub-tools/journey/support")
PUBLIC_FILES = (
    ".gitattributes", ".gitignore", "README.md", "build_release.py", "install.cmd",
    "install.py", "launch-journey-support.cmd", "requirements.txt",
)
# Deliberately enumerate files, not globs: the installed tree also contains private
# sessions, capture fixtures, tools for building data, and unrelated game tools.
LIVE_FILES = (
    "journey_apply_update.py", "journey_choice_hud.py", "journey_choice_positions.py", "journey_click.py",
    "journey_deck.py", "journey_display_settings.py", "journey_dock.py", "journey_gear.py",
    "journey_hud_content.py", "journey_identity.py", "journey_journal.py",
    "journey_live_engine.py", "journey_live_panel.py", "journey_manual_setup.py",
    "journey_menu_ocr.py", "journey_preview.py", "journey_result.py", "journey_reward_text.py",
    "journey_reward_titles.py", "journey_skill_shelf.py", "journey_speed.py",
    "journey_speed_icons.py", "journey_theme.py", "journey_typeface.py", "journey_update.py",
    "journey-arcana-thumbnails.npz", "journey-difficulty-routes.json", "journey-event-rewards.json",
    "journey-reward-titles.npz", "journey-selection-art.zip", "journey-skill-icons.zip",
    "journey-skill-sources.json",
)


def release_version(module: bytes) -> str:
    # Read the same VERSION as the UI without importing any part of the application.
    for node in ast.parse(module).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = (node.target,)
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "VERSION" for t in targets):
            if isinstance(node.value, ast.Constant) and isinstance(value := node.value.value, str):
                if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
                    return value
            break
    raise ValueError("journey_update.py must declare a literal VERSION in MAJOR.MINOR.PATCH form")


def payload() -> dict[str, bytes]:
    # In a published checkout this script is at the root. Only the installed layout
    # keeps the public wrappers here and its live modules one directory above them.
    root = HERE.parent if HERE.name == "distribution" and not (HERE / "sub-tools").exists() else HERE
    files = {Path(name): HERE / name for name in PUBLIC_FILES}
    for relative in (Path("sub-tools/wincap.py"), *(SUPPORT / name for name in LIVE_FILES)):
        files[relative] = root / relative
    result = {}
    for relative, path in files.items():
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Not an ordinary release input: {path}")
        data = path.read_bytes()
        if path.suffix not in {".npz", ".zip"}:
            data = data.replace(b"\r\n", b"\n")
            if path.suffix == ".cmd":
                data = data.replace(b"\n", b"\r\n")
        result[relative.as_posix()] = data
    return result


def build(output: Path) -> None:
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"Choose a new or empty output directory: {output}")
    files = payload()
    version = release_version(files[(SUPPORT / "journey_update.py").as_posix()])
    release = f"starsavior-journey-support-v{version}"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".staging-", dir=output) as temporary:
        work = Path(temporary)
        source = work / "source"
        archive = work / f"{release}.zip"
        with ZipFile(archive, "x", compression=ZIP_STORED) as bundle:
            for relative, data in sorted(files.items()):
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                # STORED avoids zlib-version variation. ZipInfo defaults to the ZIP
                # epoch; set the host and regular-file mode independently of this OS.
                info = ZipInfo(f"{release}/{relative}", date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, data)
        source.rename(output / source.name)
        archive.rename(output / archive.name)
    print(output / "source")
    print(output / f"{release}.zip")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new or empty output directory (nothing is overwritten)")
    args = parser.parse_args()
    try:
        build(args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Build failed: {error}\n")
