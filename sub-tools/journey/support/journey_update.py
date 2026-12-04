"""Check, download and hand off public GitHub releases. Call network functions off the Tk thread."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import quote
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

VERSION = '1.0.3'
REPOSITORY = 'q1926313-art/starsavior-journey-support'

_TIMEOUT = 8.0
_DOWNLOAD_TIMEOUT = 30.0
_MAX_JSON = 1024 * 1024
_MAX_PACKAGE = 64 * 1024 * 1024
_SUPPORT = 'sub-tools/journey/support'
APPLY_SCRIPT = f'{_SUPPORT}/journey_apply_update.py'
_REQUIRED = (APPLY_SCRIPT, f'{_SUPPORT}/journey_live_panel.py', f'{_SUPPORT}/journey_update.py',
             'launch-journey-support.cmd', 'requirements.txt')
# support → journey → sub-tools → the folder holding launch-journey-support.cmd
INSTALL_ROOT = Path(__file__).resolve().parents[3]
_HEADERS = {'Accept': 'application/vnd.github+json', 'User-Agent': 'StarSavior-Journey-Support',
            'X-GitHub-Api-Version': '2022-11-28'}
_STABLE_TAG = re.compile(r'v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                         r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')


@dataclass(frozen=True, slots=True)
class ReleasePackage:
    version: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class UpdateResult:
    state: str
    message: str
    package: ReleasePackage | None = None


_INVALID = UpdateResult('invalid', 'GitHub의 정식 릴리스 정보를 읽을 수 없습니다.')
_UNAVAILABLE = UpdateResult('unavailable', '지금은 GitHub에서 업데이트를 확인할 수 없습니다. 잠시 후 다시 시도하세요.')


def _remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def _prefix(response, sock, limit, deadline):
    data = bytearray()
    while len(data) < limit and not response.isclosed():
        sock.settimeout(_remaining(deadline))
        chunk = response.read1(min(65536, limit - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    _remaining(deadline)
    return data


def _get(resource: str, deadline: float) -> tuple[int, object]:
    # Direct TLS, fixed host and paths. HTTP redirects are not followed.
    with closing(HTTPSConnection('api.github.com', timeout=_remaining(deadline))) as connection:
        connection.request('GET', f'/repos/{REPOSITORY}/{resource}', headers=_HEADERS)
        sock = connection.sock
        sock.settimeout(_remaining(deadline))
        with connection.getresponse() as response:
            status = response.status
            if status == 403:
                if response.getheader('X-RateLimit-Remaining') == '0' or response.getheader('Retry-After'):
                    return 429, None
                reason = _prefix(response, sock, 4096, deadline).lower()
                if b'rate limit' in reason or b'abuse detection' in reason:
                    return 429, None
            if status != 200:
                return status, None
            length = response.getheader('Content-Length')
            size = int(length) if length is not None else None
            if size is not None and not 0 <= size <= _MAX_JSON:
                raise ValueError('invalid metadata size')
            body = _prefix(response, sock, _MAX_JSON + 1, deadline)
            if len(body) > _MAX_JSON:
                raise ValueError('oversized metadata')
            if size is not None and len(body) != size:
                raise HTTPException('incomplete metadata')
            return status, json.loads(body)


def _package(tag: str, version: str, assets: object) -> ReleasePackage | None:
    name = f'starsavior-journey-support-v{version}.zip'
    url = f'https://github.com/{REPOSITORY}/releases/download/{quote(tag, safe="")}/{name}'
    for asset in assets if isinstance(assets, list) else ():
        if not isinstance(asset, dict) or asset.get('name') != name:
            continue
        size, digest = asset.get('size'), asset.get('digest')
        # The API digest, fetched over TLS from the fixed host, is the trust anchor for the download.
        if (asset.get('browser_download_url') == url and type(size) is int and 0 < size <= _MAX_PACKAGE
                and isinstance(digest, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest)):
            return ReleasePackage(version, url, size, digest.removeprefix('sha256:'))
    return None


def _release(payload: object) -> UpdateResult:
    if not isinstance(payload, dict) or payload.get('draft') is not False or payload.get('prerelease') is not False:
        return _INVALID
    tag = payload.get('tag_name')
    if not isinstance(tag, str) or len(tag) > 255 or not (match := _STABLE_TAG.fullmatch(tag)):
        return _INVALID
    published = tuple(map(int, match.groups()))
    installed = tuple(map(int, VERSION.split('.')))
    if published > installed:
        package = _package(tag, '.'.join(map(str, published)), payload.get('assets'))
        if package is None:
            return UpdateResult('no_package', f'새 버전 {tag}이 있지만 설치 파일을 확인할 수 없습니다.')
        return UpdateResult('available', f'새 버전이 있습니다: {tag}', package)
    if published < installed:
        return UpdateResult('ahead', f'설치 버전이 더 높습니다 (설치 v{VERSION} · 배포 {tag}).')
    return UpdateResult('current', f'최신 버전입니다: v{VERSION}')


def check_update() -> UpdateResult:
    """Check once without credentials or file access; only a newer verified release has a package."""
    deadline = monotonic() + _TIMEOUT
    try:
        status, payload = _get('releases/latest', deadline)
        if status == 200:
            return _release(payload)
        if status == 404:
            # GitHub also returns 404 for a hidden/missing repository. Only an
            # accessible release list establishes that there is no designated latest.
            status, listing = _get('releases?per_page=1', deadline)
            if status == 200:
                if not isinstance(listing, list):
                    return _INVALID
                return UpdateResult('no_release', 'GitHub에 최신으로 지정된 정식 릴리스가 없습니다.')
        if status == 429:
            return UpdateResult('rate_limited', 'GitHub 요청 한도에 도달했습니다. 잠시 후 다시 확인하세요.')
        if status == 404:
            return UpdateResult('access', 'GitHub에서 공개 저장소를 찾을 수 없습니다.')
        if status in (401, 403):
            return UpdateResult('access', 'GitHub가 저장소 접근을 허용하지 않았습니다.')
    except TimeoutError:
        return UpdateResult('timeout', 'GitHub 응답 시간이 초과됐습니다. 잠시 후 다시 확인하세요.')
    except (ValueError, RecursionError):
        return _INVALID
    except (HTTPException, OSError):
        return _UNAVAILABLE
    return _UNAVAILABLE


def _declared_version(module: bytes) -> str | None:
    for node in ast.parse(module).body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets)
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            return node.value.value
    return None


def download_package(package: ReleasePackage, destination: Path) -> Path:
    """Download and verify the release ZIP, extract it into an empty folder, and return its root."""
    request = Request(package.url, headers={'User-Agent': _HEADERS['User-Agent'], 'Accept': 'application/octet-stream'})
    with urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
        data = response.read(package.size + 1)
    if len(data) != package.size or hashlib.sha256(data).hexdigest() != package.sha256:
        raise ValueError('내려받은 파일이 GitHub 릴리스 정보와 다릅니다.')
    top = f'starsavior-journey-support-v{package.version}'
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            for name in names:
                parts = PurePosixPath(name).parts
                if (parts[:1] != (top,) or len(parts) < 2 or '\\' in name or ':' in name
                        or name.endswith('/') or any(part in ('', '.', '..') for part in parts)):
                    raise ValueError(f'배포 파일에 허용되지 않은 경로가 있습니다: {name}')
            if missing := [p for p in _REQUIRED if f'{top}/{p}' not in names]:
                raise ValueError('배포 파일에 필요한 파일이 없습니다: ' + ', '.join(p.rsplit('/', 1)[-1] for p in missing))
            if _declared_version(archive.read(f'{top}/{_SUPPORT}/journey_update.py')) != package.version:
                raise ValueError('배포 파일의 버전이 릴리스와 다릅니다.')
            archive.extractall(destination)
    except BadZipFile as error:
        raise ValueError('배포 파일이 올바른 ZIP이 아닙니다.') from error
    return destination / top


def launch_installer(package_root: Path, root: Path = INSTALL_ROOT) -> None:
    """Start the new release's installer; it waits for this process to exit before copying files."""
    if not (root / 'launch-journey-support.cmd').is_file():
        raise FileNotFoundError(f'설치 폴더를 찾을 수 없습니다: {root}')
    # The installer runs under the base interpreter so it never holds the venv it may rebuild.
    python = Path(getattr(sys, '_base_executable', sys.executable))
    if python.name.lower() == 'pythonw.exe':
        python = python.with_name('python.exe')
    subprocess.Popen([str(python), '-I', '-B', '-X', 'utf8', str(package_root / APPLY_SCRIPT),
                      '--pid', str(os.getpid()), '--root', str(root)],
                     cwd=package_root.parent, creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)
