"""Read public GitHub release metadata. Call check_update() off the Tk thread."""
from __future__ import annotations

import json
import re
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import quote

VERSION = '1.0.0'
REPOSITORY = 'q1926313-art/starsavior-journey-support'

_TIMEOUT = 8.0
_MAX_JSON = 1024 * 1024
_HEADERS = {'Accept': 'application/vnd.github+json', 'User-Agent': 'StarSavior-Journey-Support',
            'X-GitHub-Api-Version': '2022-11-28'}
_STABLE_TAG = re.compile(r'v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                         r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')


@dataclass(frozen=True, slots=True)
class UpdateResult:
    state: str
    message: str
    url: str | None = None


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


def _release(payload: object) -> UpdateResult:
    if not isinstance(payload, dict) or payload.get('draft') is not False or payload.get('prerelease') is not False:
        return _INVALID
    tag = payload.get('tag_name')
    if not isinstance(tag, str) or len(tag) > 255 or not (match := _STABLE_TAG.fullmatch(tag)):
        return _INVALID
    published = tuple(map(int, match.groups()))
    installed = tuple(map(int, VERSION.split('.')))
    if published > installed:
        return UpdateResult('available', f'새 버전이 있습니다: {tag}',
                            f'https://github.com/{REPOSITORY}/releases/tag/{quote(tag, safe="")}')
    if published < installed:
        return UpdateResult('ahead', f'설치 버전이 더 높습니다 (설치 v{VERSION} · 배포 {tag}).')
    return UpdateResult('current', f'최신 버전입니다: v{VERSION}')


def check_update() -> UpdateResult:
    """Check once without credentials or file access; only a newer release has a URL."""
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
