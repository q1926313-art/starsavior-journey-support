"""Resolve an observed event button's vertical slot from installed physical prompts."""
from itertools import pairwise
from weakref import WeakKeyDictionary


# Positive lookups always use Rewards.by_title. Its route-specific index skips
# empty raw sources; neither their reward count nor their absence proves an order.
_title_vetoes = WeakKeyDictionary()


def _title_evidence(rewards):
    from journey_live_engine import _literal_key, variants

    if rewards not in _title_vetoes:
        missing, canonical = {}, {}
        for i, event in enumerate(rewards.events):
            if 'script_menu' in event:  # _physical_events emits all raw rows first.
                break
            name = _literal_key(event.get('title', ''))
            eligible = rewards.allowed_ids is None or event['id'] in rewards.allowed_ids
            unbacked = eligible and not any(menu['buttons'] for menu in event.get('menus', ()))
            for key in variants((name, *event.get('aliases', ()))):
                canonical.setdefault(key, set()).add(name)
                if unbacked:
                    missing.setdefault(key, set()).add(i)
        _title_vetoes[rewards] = missing, canonical
    return _title_vetoes[rewards]


def _physical_rows(reading):
    ys = reading.centers  # Reference pixels, top to bottom, including padlocks.
    return (reading.kind == 'event' and 1 <= len(ys) <= 8 and len(ys) == len(reading.choices)
            and (not reading.locked or (len(reading.locked) == len(ys) and all(type(x) is bool for x in reading.locked)))
            and all(type(y) is int for y in ys) and ys[0] >= 105 and 314 <= ys[-1] <= 330
            and all(25 <= lower - upper <= 44 for upper, lower in pairwise(ys)))


def _button_evidence(rewards, choices, titled, possible):
    from journey_live_engine import _button_key, _button_variants, match_choices, norm

    # Words from another cut can contradict the observed menu. Punctuation OCR
    # (e.g. "???") is evidence only if that reply can occupy the observed layout.
    words = tuple(dict.fromkeys(_button_key(row['label']) for i in titled
                                if rewards.events[i].get('script_menu') == 'installed'
                                for row in rewards.events[i]['choices'] if row['label']))
    local = set(words)
    labels = tuple({'label': word} for word in words)
    literals, near, fuzzy = [], [], []
    for slot, obs in enumerate(choices):
        for key in _button_variants(obs):
            if not norm(key):
                if key in local and any(_button_key(row['label']) == key
                                        for event in possible for row in event['choices']):
                    literals.append((slot, key))
                continue
            if key in local or any((n, key) in rewards.menu_by_text for n in range(1, 9)):
                literals.append((slot, key))
            elif len(key) >= 5:
                fuzzy.append((slot, key))
                # Reuse the text matcher's unique, well-separated long-button
                # threshold. A near read can contradict order, never break a tie
                # between two different outcomes by itself.
                index, = match_choices(((key,),), labels)
                if index is not None:
                    near.append((slot, words[index]))
    return literals, near, fuzzy


def _consistent_prompts(rewards, reading, titled, possible):
    from journey_live_engine import _button_key, _literal_key, match_choices

    if not any(reading.choices):
        return possible
    literals, near, fuzzy = _button_evidence(rewards, reading.choices, titled, possible)
    if not literals and not fuzzy:
        return possible
    spellings = [(slot, key) for slot, obs in enumerate(reading.choices) for s in obs if (key := _literal_key(s))]
    kept = []
    explained = set()
    for event in possible:
        rows = event['choices']
        labels = tuple(_button_key(row['label']) for row in rows)
        if '' not in labels and any(key not in labels for _, key in literals):
            continue
        # If the text fits this prompt in a different order (including a single
        # surviving sibling), screen ordinal cannot prove the remaining slots.
        if any(labels[slot] and labels[slot] != key for slot, key in literals):
            return []
        written = tuple(_literal_key(row['label']) for row in rows)
        if any(key in written and written[slot] != key for slot, key in spellings):
            return []  # Distinct literal replies can normalize to the same word.
        if any(match_choices(((key,),), rows)[0] not in (None, slot) for slot, key in fuzzy):
            return []  # Another cut can crowd the near ranking without resolving this prompt.
        if literals and fuzzy:
            mapped = match_choices(reading.choices, rows, artwork=reading.event_card is not None)
            if any(i is not None and i != slot for slot, i in enumerate(mapped)):
                return []
        if any(key in labels and labels[slot] != key for slot, key in near):
            return []
        explained.update((slot, key) for slot, key in near if labels[slot] in ('', key))
        kept.append(event)
    return kept if all(hit in explained for hit in near) else []


def _requirements(event):
    by_card = {str(aid): tuple(terms) for aid, terms in (event.get('arcana_requirements') or {}).items()}
    cards = event.get('arcana', ())
    # Two single-card sources may have the same prerequisite under different
    # card IDs. A multi-card source must retain which card has which condition.
    if len(cards) == 1 and not by_card.keys() - {str(cards[0])}:
        card_gate = by_card.get(str(cards[0]), ())
    else:
        card_gate = tuple(sorted(by_card.items()))
    return tuple(event.get('requirements', ())), card_gate


def _common_row(rows):
    # Projection already removed raw aliases. Keep *all* reward fields, including
    # unknowns, typed skill IDs, failure/conditions and future catalog fields.
    # A shared payout is the same outcome but not a direct skill grant on click.
    first = rows[0]
    if any(r.get('script_effect') == 'unknown' for r in rows):
        return None
    common = {k: v for k, v in first.items() if k not in ('label', 'script_effect')}
    if any({k: v for k, v in r.items() if k not in ('label', 'script_effect')} != common for r in rows[1:]):
        return None
    paths = {r.get('script_effect') for r in rows}
    if len(paths) != 1 and paths != {None, 'shared'}:
        return None
    common['label'] = first['label'] if all(r['label'] == first['label'] for r in rows) else ''
    if len(paths) > 1:
        common['script_effect'] = 'possibly_shared'
    elif first.get('script_effect'):
        common['script_effect'] = first['script_effect']
    return common


def position_match(rewards, reading, unit=None, deck=()):
    """Return (physical prompt, per-screen-slot choice indices), never raw reward ordinals."""
    from journey_live_engine import variants

    if not _physical_rows(reading):
        return None, ()
    titles = variants(reading.title)
    direct = {i for title in titles for i in rewards.by_title.get(title, ())}
    if not direct:
        return None, ()
    missing, canonical = _title_evidence(rewards)
    titled = direct | {i for title in titles for i in missing.get(title, ())}
    names = {name for title in titles for name in canonical.get(title, ())}
    if len(names) != 1 or not next(iter(names)):
        return None, ()  # Conflicting OCR titles, including a colliding title alias.

    art = reading.event_card
    # An actual current badge outranks a setup deck. An incomplete deck cannot
    # eliminate a competing card that could be in an unread slot.
    deck_ids = set(deck) if deck and None not in deck else None
    possible = []
    for i in sorted(titled):
        event = rewards.events[i]
        if not rewards._eligible_unit(event, unit if unit is not None else event.get('unit')):
            continue
        cards = event.get('arcana', ())
        if art is not None and art not in cards:
            continue
        if art is None and cards and deck_ids is not None and deck_ids.isdisjoint(cards):
            continue
        if event.get('script_menu') != 'installed':
            return None, ()  # Neither missing nor historical scripts establish today's prompt length/order.
        if len(event['choices']) == len(reading.centers):
            possible.append(event)
    if not possible:
        return None, ()
    possible = _consistent_prompts(rewards, reading, titled, possible)
    if not possible or (unit is None and all(e.get('unit') is not None for e in possible)):
        return None, ()  # Unknown owners can veto; they cannot grant an owned result.
    first = possible[0]
    gates = _requirements(first)
    if any(_requirements(e) != gates for e in possible[1:]):
        return None, ()

    if len(possible) == 1:
        event = {**first, 'position_match': True}
        order = tuple(i if row.get('script_effect') != 'unknown' else None for i, row in enumerate(first['choices']))
    else:
        rows = [_common_row(group) for group in zip(*(e['choices'] for e in possible), strict=True)]
        order = tuple(i if row is not None else None for i, row in enumerate(rows))
        if not any(i is not None for i in order):
            return None, ()

        def identity(e):
            return e['id'], e.get('unit'), e.get('source'), e.get('arcana')

        source = identity(first)
        if all(identity(e) == source for e in possible[1:]):
            event = dict(first)  # Multiple cuts, but the very same event source.
        else:
            slots = tuple(range(len(order)))
            cards = set(first.get('arcana', ())).intersection(*(e.get('arcana', ()) for e in possible[1:]))
            event = {
                'id': None, 'title': first['title'], 'consensus': tuple(dict.fromkeys(e['id'] for e in possible)),
                'source_orders': tuple((e.get('source'), slots) for e in possible),
                'arcana': tuple(sorted(cards)), 'alternatives': (), 'route_unverified': False, 'archived_labels': False,
                'has_prerequisites': any(e.get('requirements') or e.get('arcana_requirements') for e in possible),
            }
        # A representative cut's differing label, reward or anchor cannot leak.
        event.update({
            'position_match': True, 'script_menu': 'installed',
            'choices': [row if row is not None else {'label': '', 'script_effect': 'unknown'} for row in rows],
            'script_anchors': tuple(a[0] if len(set(a)) == 1 else None
                                    for a in zip(*(e['script_anchors'] for e in possible), strict=True)),
        })
    if art is not None:
        event['observed_event_card'] = art
    return (event, order) if any(i is not None for i in order) else (None, ())
