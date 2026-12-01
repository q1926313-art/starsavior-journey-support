"""Player-facing projection of the reward catalog. Never use display text to bind a button."""
import re

from journey_result import potential_display_name


_POOL = re.compile(r'(?:보상군|선택 보상) #\S+ 후보(?: \d+행)? \([^)]*\): ')
_DUPLICATE = re.compile(r'^보상 #\S+: 두 표에 중복되어 실제 연결 미확인 — ')
# A named reference can itself contain “(이름 후보: A / B)”. Those aren't two reward rows.
_MEMBER_SEPARATOR = re.compile(r' / (?![^()]*\))')
_CONTENT_TAG = re.compile(r' \[[A-Z][A-Z0-9_]*\]$')
_NAMED_REF = re.compile(r'(여정 아이템|여정 효과|능력치 잠재력|잠재력) #\S+?(?: \((?:이름 미확인|이름 후보: (.+))\))?')
_AMOUNT = re.compile(r' (×-?\d+(?:~-?\d+)?|[+-]\d+(?:~[+-]\d+)?|\(수량 원표 미기재\)|\((?:Quantity|Stat)Min=[^)]*\))$')
_BOUNDS = re.compile(r'\((?:Quantity|Stat)Min=([^,]+), (?:Quantity|Stat)Max=([^)]*)\)')
_INTERNAL = re.compile(r'#[\w-]+|@@|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+|\b(?:None|True|False)\b')
_COST = re.compile(r'(.+?) (\S+?)(개)? (이상 필요|필요|소모)')
_POSSIBLE = '가능한 보상:'
_STATS = {'JST_POWER': '힘', 'JST_HEALTH': '체력', 'JST_ENDURANCE': '인내', 'JST_FOCUS': '집중', 'JST_PROTECT': '보호'}


def player_name(text):
    return text if not _INTERNAL.search(text) else ''


def catalog_skill_name(text):
    return player_name(potential_display_name(text))


def _quantity(amount):
    if not amount or not amount.startswith('('):
        return ' ' + amount if amount else ''
    if bounds := _BOUNDS.fullmatch(amount):
        low, high = bounds.groups()
        if high == 'None' and re.fullmatch(r'-?\d+', low):
            return f' (최소 {low})'
        if low == 'None' and re.fullmatch(r'-?\d+', high):
            return f' (최대 {high})'
    return ''  # Missing or contradictory bounds aren't a quantity.


def condition_text(text):
    if text.startswith(('미확인 요구 조건 ', '콘텐츠 조건 ')):
        return '조건 미확인'
    if text.startswith('선행 완료: ') and not player_name(text):
        return '선행 이벤트 완료 필요'
    if cost := _COST.fullmatch(text):
        subject, count, unit, verb = cost.groups()
        subject = _STATS.get(subject, subject)
        if verb == '이상 필요' and not re.fullmatch(r'-?\d+', count):
            return (player_name(subject) or '능력치') + ' 조건 확인 필요'
        quantity = f' {count}{unit or ""}' if re.fullmatch(r'-?\d+', count) else ''
        if named := _NAMED_REF.fullmatch(subject):
            names = [name for raw in (named[2] or '').split(' / ') if (name := player_name(raw))]
            if names:
                return '가능한 조건:\n' + '\n'.join(f'  · {name}{quantity} {verb}' for name in names)
            subject = named[1]
        fallback = '능력치' if verb == '이상 필요' else '아이템' if unit else '자원'
        return f'{player_name(subject) or fallback}{quantity} {verb}'
    return player_name(text) or '조건 미확인'


def _reference(text, catalog_names):
    """One reference = one block; its members are possibilities, not a choice count or odds."""
    content = _DUPLICATE.sub('', text)
    possible = content != text
    members = []
    for reference in content.split(' | '):
        pool = _POOL.match(reference)
        if pool:
            possible = True
        leaves = _MEMBER_SEPARATOR.split(reference[pool.end():]) if pool else (reference,)
        for leaf in leaves:
            body = _CONTENT_TAG.sub('', leaf)
            possible |= body != leaf
            # Removal counts in the raw data do not say how many statuses are removed.
            body = body.partition(' (원표 수량 ')[0]
            amount = _AMOUNT.search(body)
            quantity = _quantity(amount[1]) if amount else ''
            base = body[:amount.start()] if amount else body
            kind, _, name = base.partition(': ')
            if named := _NAMED_REF.fullmatch(base):
                kind, choices = named.groups()
                names = choices.split(' / ') if choices else ('',)
                possible |= bool(choices)
            elif kind in ('잠재력', '능력치 잠재력', '여정 효과') and name:
                names = (name,)
            elif base.startswith(('미확인 보상 유형 ', '보상 #', '보상군 #', '선택 보상 #')):
                kind, names = '보상 미확인', ('',)
            else:
                kind, names = ('능력치' if base.startswith('JST_') else ''), (_STATS.get(base, base),)
            for raw in names:
                known_skill = kind == '잠재력' and raw in catalog_names
                name = catalog_skill_name(raw) if known_skill else player_name(raw)
                display = name or kind or '보상 미확인'
                if name and kind in ('잠재력', '능력치 잠재력', '여정 효과'):
                    display = f'{kind}: {name}'
                # A typed skill needs a name, not a quantity. A buff with that name isn't a skill.
                skill = name if known_skill or kind == '능력치 잠재력' else ''
                members.append((display + quantity, skill, '능력치 잠재력' if kind == '능력치 잠재력' else '할인 가능'))
    return possible, members


def project_choice(row, potential_names):
    """Format each independent reward, its branches and the corresponding skill sources together."""
    terms = tuple(condition_text(text) for text in row.get('conditions', ()))
    shared = '공통 결과' if row.get('script_effect') == 'shared' else ''
    sources = {name: [] for pid in row.get('potential_ids', ())
               if (name := catalog_skill_name(potential_names.get(pid, '')))}
    lines = [shared] if shared else []
    failure = row.get('failure', ())
    for branch, entries in (('성공', row.get('success', ())), ('실패', failure)):
        if branch == '실패' and not failure:
            continue
        if failure:
            lines.append(branch)
        if not entries:
            lines.append('보상 미확인')
        when = branch + ' 시' if failure else '조건 충족 시' if terms else ''
        for text in entries:
            possible, members = _reference(text, potential_names.values())
            if possible:
                lines.append(_POSSIBLE)
            lines.extend(('  · ' if possible else '') + value for value in dict.fromkeys(m[0] for m in members))
            for _, skill, kind in members:
                if skill:
                    note = ' · '.join(filter(None, (shared, when, *terms, '가능한 보상' if possible else '', kind)))
                    sources.setdefault(skill, []).append(note)
    direct = '공통 결과 · 할인 가능' if shared else '할인 가능'
    return ('\n'.join(lines), '\n'.join(terms),
            tuple((name, note) for name, notes in sources.items() for note in notes or (direct,)))
