"""In-memory journal of observed choices, screen effects, and potential skills."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from journey_live_engine import Row
from journey_reward_text import catalog_skill_name

if TYPE_CHECKING:
    from journey_live_engine import PotentialLine, Snapshot


RESULT_WINDOW = 7.0
_EMPTY = '아직 기록된 여정 선택, 화면 결과 또는 잠재력 변화가 없어요.'
_CHOICE_SCREENS = {'여정 이벤트', '휴식', '훈련', '보상 선택'}
_PREP_SCREENS = {'아르카나 편성', '여정 시작'}
_UNKNOWN_TITLES = {'이벤트 미식별', '여정 이벤트'}
_UNREAD_AMOUNTS = {'증가 · 수치 미확인': '+', '감소 · 수치 미확인': '-'}
_UNCONFIRMED_CHOICE = '선택 후보 · 결과 미확인'


@dataclass(frozen=True, slots=True)
class PotentialChoiceRow(Row):
    # (displayed name, source of the prediction). Row.potentials stays a tuple
    # of plain names for the panel, and both fields survive the worker pipe.
    potential_sources: tuple[tuple[str, str], ...] = ()


def choice_with_sources(label, reward, detail, sources):
    sources = tuple(dict.fromkeys(sources))
    if not sources:
        return Row(label, reward, detail)
    names = tuple(dict.fromkeys(name for name, _ in sources))
    return PotentialChoiceRow(label, reward, detail, names, potential_sources=sources)


def event_title(snapshot: Snapshot) -> str:
    if snapshot.screen != '여정 이벤트':
        return ''
    if snapshot.status == '추천':
        # The headline is the recommended button; the engine prefixes the reason with the title.
        title, separator, _ = snapshot.detail.partition(' · ')
        if not separator:
            return ''
    else:
        title = snapshot.headline
    title = title.strip()
    if title in _UNKNOWN_TITLES or any(title == row.label.strip() for row in snapshot.rows):
        return ''
    return title


def _date(snapshot: Snapshot) -> str:
    return snapshot.progress.date.strip() if snapshot.progress.fresh_date else ''


def _heading(snapshot: Snapshot, label: str) -> str:
    return ' · '.join(filter(None, (_date(snapshot), label)))


@dataclass(frozen=True, slots=True)
class _Menu:
    screen: str
    title: str
    date: str
    labels: tuple[str, ...]

    @classmethod
    def read(cls, snapshot: Snapshot) -> _Menu:
        return cls(snapshot.screen, event_title(snapshot), _date(snapshot),
                   tuple(' '.join(row.label.removeprefix('잠김 · ').split()) for row in snapshot.rows))

    def differs(self, current: _Menu) -> bool:
        return bool(self.screen != current.screen or self.labels != current.labels
                    or (self.title and current.title and self.title != current.title)
                    or (self.date and current.date and self.date != current.date))


@dataclass(slots=True)
class _Receipt:
    name: str
    kind: str
    detail: str
    logged: bool = True

    def matches(self, detail: str) -> bool:
        prior = self.detail
        return (not prior or not detail or prior == detail
                or (prior in _UNREAD_AMOUNTS and detail.startswith(_UNREAD_AMOUNTS[prior]))
                or (detail in _UNREAD_AMOUNTS and prior.startswith(_UNREAD_AMOUNTS[detail])))

    def text(self) -> str:
        return f'  {self.name} · {self.kind}' + (f' · {self.detail}' if self.detail else '')


@dataclass(slots=True)
class _Entry:
    heading: str
    body: tuple[str, ...] = ()
    choice: bool = False
    receipts: list[_Receipt] = field(default_factory=list)

    def text(self) -> str:
        lines = [self.heading, *self.body]
        if self.choice:
            lines.append('  클릭 뒤 화면에서 확인한 결과:' if self.receipts else '  화면에서 확인된 결과 없음')
        lines.extend('  ' + receipt.text() if self.choice else receipt.text() for receipt in self.receipts)
        return '\n'.join(lines)


@dataclass(slots=True)
class _Pending:
    menu: _Menu
    entry: _Entry
    clicked_at: float


def _level(level: int) -> str:
    if level == -1:
        return 'Lv.MAX'
    return f'Lv.{level}' if level else '미습득'


@dataclass(frozen=True, slots=True)
class SkillRow:
    name: str
    detail: str = ''
    discount: str = ''  # Current total (“40%”) or a separately observed increase (“+10%”).


@dataclass(slots=True)
class _Potential:
    level: int | None = None
    last_discount: int | None = None  # Change log baseline, even if no longer current.
    discount_current: bool = False
    price: int | None = None
    toast_status: str = ''
    click_acquired: bool = False
    rise: _Receipt | None = None
    selected_at: float | None = None
    selected_sources: tuple[str, ...] = ()

    def confirm_after_choice(self, sampled_at: float) -> None:
        if self.selected_at is not None and sampled_at > self.selected_at:
            self.selected_at = None
            self.selected_sources = ()

    def shelf_row(self, name: str) -> SkillRow:
        status = self.toast_status
        if self.level:
            status = _level(self.level)
        parts = [status] if status else []
        if self.click_acquired:
            parts = ['습득']
            if self.level:
                parts.append(_level(self.level))
        discount = ''
        if self.discount_current:
            discount = f'{self.last_discount}%'
        elif self.rise is not None:
            discount = '+' + self.rise.detail.removesuffix(' 증가') if self.rise.detail else '할인↑'
        if self.selected_at is not None:
            parts.append(_UNCONFIRMED_CHOICE)
            if self.selected_sources:
                parts.append(' / '.join(self.selected_sources))
        return SkillRow(name, ' · '.join(parts), discount)

    def read_management(self, row: PotentialLine) -> None:
        discount = row.discount
        if row.level == -1:
            self.price = None
            self.rise = None
            self.discount_current = False
        else:
            same_level = self.level == row.level and not (row.level == 0 and self.toast_status == '습득')
            if not same_level or (discount is not None
                                  and (not self.discount_current or discount != self.last_discount)):
                self.price = None
            elif discount is None and row.price is not None and self.price not in (None, row.price):
                # A different cost at the same level can contradict an old discount.
                self.discount_current = False
            if row.price is not None:
                self.price = row.price
            if discount is not None:
                self.discount_current = True
                self.rise = None
        if discount is not None:
            self.last_discount = discount
        self.level = row.level
        self.toast_status = ''


class SessionJournal:
    """Journal for one live run. All timestamps use the caller's monotonic clock."""

    def __init__(self) -> None:
        self.revision = 0
        self._entries: list[_Entry] = []
        self._pending: _Pending | None = None
        self._last_sampled_at: float | None = None
        self._visible_receipts: dict[tuple[str, str], _Receipt] = {}
        self._potentials: dict[str, _Potential] = {}
        self._turn: int | None = None
        self._finished = False

    def clear(self) -> None:
        """Reset both the displayed journal and all observation state."""
        if self._entries:
            self.revision += 1
        self._entries.clear()
        self._pending = None
        self._last_sampled_at = None
        self._visible_receipts.clear()
        self._potentials.clear()
        self._turn = None
        self._finished = False

    def text(self) -> str:
        return '\n\n'.join(entry.text() for entry in self._entries) or _EMPTY

    def skill_rows(self) -> tuple[SkillRow, ...]:
        """Return live shelf rows in first-observed order, independent of text revisions."""
        return tuple(skill.shelf_row(name) for name, skill in self._potentials.items())

    def record_choice(self, snapshot: Snapshot, index: int, now: float) -> None:
        """Record the selected physical button; grant only skills bound directly to that button."""
        if not 0 <= index < len(snapshot.rows) or snapshot.rows[index].locked:
            return
        row = snapshot.rows[index]
        menu = _Menu.read(snapshot)
        body = [f'  {index + 1}번 · {row.label.strip() or "문구 미확인"}']
        if row.uncertainty:
            body[0] += f' · {row.uncertainty}'
        for label, value in (('예상 보상', row.reward), ('예상 조건·상세', row.detail)):
            if parts := value.strip().splitlines():
                if len(parts) == 1:
                    body.append(f'  {label}: {parts[0]}')
                else:
                    body.append(f'  {label}:')
                    body.extend('    ' + line for line in parts)
        if row.click_skills:
            body.append('  선택으로 습득: ' + ', '.join(row.click_skills))
        entry = _Entry(_heading(snapshot, f'선택 클릭 · {menu.title or menu.screen}'), tuple(body), choice=True)
        self._entries.append(entry)
        self._pending = _Pending(menu, entry, now)
        sources = {}
        for name, source in getattr(row, 'potential_sources', ()):
            sources.setdefault(name, []).append(source)
        for name in row.click_skills:
            skill = self._potential(name)
            skill.click_acquired = True
            skill.selected_at = None
            skill.selected_sources = ()
            if skill.level == 0:
                skill.price = None
        for name in row.potentials:
            if (name := name.strip()) and name not in row.click_skills:
                skill = self._potential(name)
                skill.selected_at = now
                skill.selected_sources = tuple(sources.get(name, ()))
        # A toast already pictured on the clicked screen is not a new result of this click.
        pictured = {}
        for award in snapshot.awards:
            if not (name := award.name.strip()):
                continue
            key = (name, award.kind)
            detail = award.detail.strip()
            receipt = pictured.get(key) or self._visible_receipts.get(key)
            if receipt is None or not receipt.matches(detail):
                receipt = _Receipt(name, award.kind, detail, logged=False)
                self._observe_skill_receipt(receipt)
            pictured[key] = receipt
        self._visible_receipts = pictured
        self.revision += 1

    def observe(self, snapshot: Snapshot, sampled_at: float) -> None:
        """Process an accepted live frame using its sample time, not delivery time."""
        if self._last_sampled_at is not None and sampled_at <= self._last_sampled_at:
            return
        prep = bool(snapshot.selection or snapshot.screen in _PREP_SCREENS)
        if prep:
            self.clear()
        elif snapshot.progress.fresh_date:
            if _date(snapshot) == '여정 종료':
                self._finished = True
            elif (turn := snapshot.progress.turn) is not None:
                # A surviving end-of-run HUD can still show the last observed turn.
                if (self._finished and self._turn is None) or (self._turn is not None and turn < self._turn):
                    self.clear()
                self._turn = turn
        self._last_sampled_at = sampled_at
        if prep:
            return
        pending = self._pending
        link = None
        if pending is not None and sampled_at > pending.clicked_at:
            if (sampled_at >= pending.clicked_at + RESULT_WINDOW
                    or snapshot.progress.potentials_visible
                    or snapshot.screen in ('잠재력 관리', '아르카나 상세')
                    or (snapshot.screen in _CHOICE_SCREENS and pending.menu.differs(_Menu.read(snapshot)))):
                self._pending = None
            else:
                link = pending.entry
        # Pre-click frames may reveal independent receipts, but cannot link or close a later click.
        changed = self._observe_receipts(snapshot, link, sampled_at)
        if snapshot.progress.potentials_visible:
            changes = self._potential_changes(snapshot, sampled_at)
            if changes:
                self._entries.append(_Entry(_heading(snapshot, '잠재력 관리에서 확인한 변화'), changes))
                changed = True
        if changed:
            self.revision += 1

    def _observe_receipts(self, snapshot: Snapshot, link: _Entry | None, sampled_at: float) -> bool:
        changed = False
        visible: dict[tuple[str, str], _Receipt] = {}
        independent = None
        for award in snapshot.awards:
            if not (name := award.name.strip()):
                continue
            key = (name, award.kind)
            detail = award.detail.strip()
            # A held toast is one receipt even when only some frames reveal its amount.
            receipt = visible.get(key) or self._visible_receipts.get(key)
            if receipt is not None and receipt.matches(detail):
                if detail and detail not in _UNREAD_AMOUNTS and (not receipt.detail or receipt.detail in _UNREAD_AMOUNTS):
                    receipt.detail = detail
                    changed |= receipt.logged
            else:
                if link is not None:
                    entry = link
                else:
                    if independent is None:
                        independent = _Entry(_heading(snapshot, '화면 결과 (연결된 클릭 없음)'))
                        self._entries.append(independent)
                    entry = independent
                receipt = _Receipt(name, award.kind, detail)
                self._observe_skill_receipt(receipt, sampled_at)
                entry.receipts.append(receipt)
                changed = True
            visible[key] = receipt
        self._visible_receipts = visible
        return changed

    def _potential(self, name: str) -> _Potential:
        skill = self._potentials.get(name)
        if skill is None:
            self._potentials[name] = skill = _Potential()
        return skill

    def _observe_skill_receipt(self, receipt: _Receipt, sampled_at: float | None = None) -> None:
        kind = receipt.kind
        if kind not in {'잠재력 제공/해금', '습득', '할인'}:
            return
        skill = self._potential(receipt.name)
        if sampled_at is not None:
            skill.confirm_after_choice(sampled_at)
        if kind == '할인':
            skill.rise = receipt
            skill.discount_current = False
            skill.price = None
        elif kind == '습득':
            skill.toast_status = '습득'
            if skill.level == 0:
                skill.price = None
        elif not skill.toast_status:
            skill.toast_status = '제공/해금'

    def _potential_changes(self, snapshot: Snapshot, sampled_at: float) -> tuple[str, ...]:
        changes = []
        visible = {}
        for row in snapshot.progress.potentials:
            if not (name := catalog_skill_name(row.name.strip())):
                continue
            # Distinct IDs can have identical display names. Two conflicting
            # rows in one picture cannot establish a temporal level/price change.
            if name in visible and visible[name] != row:
                visible[name] = None
            else:
                visible[name] = row
        for name, row in visible.items():
            if row is None:
                continue
            skill = self._potential(name)
            if skill.level is not None and row.level != skill.level:
                label = '습득 확인' if skill.level == 0 else '레벨 변화'
                changes.append(f'  {name} · {label}: {_level(skill.level)} → {_level(row.level)}')
            if row.discount is not None and skill.last_discount is not None and row.discount != skill.last_discount:
                changes.append(f'  {name} · 할인율 변화: {skill.last_discount}% → {row.discount}%')
            skill.read_management(row)
            skill.confirm_after_choice(sampled_at)
        return tuple(changes)
