"""Read-only advice for character-sensitive Journey charm rewards, not equipment or shops.

278314 sources: CLIENT_JOURNEY_SELECT_REWARD_TEMPLET (offer membership),
CLIENT_JOURNEY_ITEM_TEMPLET_1 (ST_CHARM, RecommendClass), and
CLIENT_BATTLE_EFFECT_TEMPLET (all offers below target UNIT_LEADER).
Korean names are from arcana-db/journey_items.json (273138). The verified
offers use unique catalog names; neither effect text nor a badge is needed.
Examples: handoff/main-0109/m17/reward-003600.jpg and reward-225620.jpg.
"""
from __future__ import annotations

_RANGED = ('NURT_RANGER', 'NURT_CASTER', 'NURT_ASSASSIN')
_DEFENSE = ('NURT_DEFENDER', 'NURT_SUPPORTER')
_SUPPORT = ('NURT_SUPPORTER',)
_STRIKER = ('NURT_STRIKER',)

# Class recommendations are not eligibility requirements. Unmarked names below
# establish offer membership but do not have evidence for a role-based ranking.
_CHARMS = {
    '폭신폭신 인형 친구': (5061001, _RANGED),
    '관상용 흡혈식물': (5061002, _RANGED),
    '기사회생 구급약': (5061003, _RANGED),
    '기사의 명예': (5061004, _RANGED),
    '춤추는 톱날': (5061005, _RANGED),
    '성가신 뻐꾸기 시계': (5062001, _DEFENSE),
    '메아리치는 축복': (5062002, _DEFENSE),
    '이중 뿔피리': (5062003, _SUPPORT),
    '독살스러운 파수꾼': (5062004, _DEFENSE),
    '비어 있는 새장': (5062005, _SUPPORT),
    '강철꽃': (5062006, _SUPPORT),
    '기사의 영광': (5062007, _SUPPORT),
    '레터 프레스': (5062008, _DEFENSE),
    '균형의 천칭': (5063001, _STRIKER),
    '임전무퇴': (5063002, _STRIKER),
    '연작의 딥펜': (5063003, _STRIKER),
    '결의에 찬 결투 장갑': (5063004, _STRIKER),
    '빚쟁이의 전략': (5063005, _STRIKER),
    '놓칠 수 없는 기회': (5064004, ()),
    '굶주린 광대 가면': (5064005, ()),
    '일찍 일어난 새': (5064008, ()),
    '얼어붙은 펜던트': (5064009, ()),
    '도망자의 망토': (5064010, ()),
    '저주받은 향로': (5064012, ()),
    '불씨 유리병': (5064013, ()),
    '흉터 수확 낫': (5064014, ()),
    '늑대의 계약서': (5064015, ()),
    '위기 탈출 장난감': (5064016, ()),
}

# Distinct all-charm choice sets with at least one role recommendation; IDs in
# comments are the matching SelectRewardId values, not item availability claims.
_OFFERS = frozenset(map(frozenset, (
    (5061002, 5062002, 5063002),  # 221, 17001
    (5061003, 5062003, 5063003),  # 222, 17008
    (5061002, 5062003, 5063002),  # 223, 17003
    (5061003, 5062002, 5063003),  # 224, 17006
    (5061002, 5062003, 5063003),  # 225
    (5061004, 5062004, 5063004),  # 241, 17101
    (5061005, 5062005, 5063005),  # 242, 17102
    (5061004, 5062005, 5063004),  # 243
    (5061005, 5062004, 5063005),  # 244
    (5061005, 5062005, 5063004),  # 245
    (5061002, 5062002, 5063003),  # 17002
    (5062003, 5063003, 5064012),  # 17004
    (5062002, 5063002, 5064012),  # 17005
    (5061003, 5062003, 5063002),  # 17007
    (5061002, 5063003, 5064010),  # 17010
    (5061003, 5062003, 5064008),  # 17011
    (5062002, 5063002, 5064004),  # 17012
    (5062006, 5064005, 5064009),  # 17103
    (5062007, 5064014, 5064016),  # 17104
    (5061004, 5062008, 5064013),  # 17105
    (5061005, 5062004, 5063004),  # 17106
    (5062005, 5063005, 5064009),  # 17107
    (5062006, 5064005, 5064014),  # 17108
    (5061004, 5062007, 5064016),  # 17109
    (5061005, 5062008, 5064013),  # 17110
    (5062006, 5063004, 5064009),  # 17111
    (5062008, 5063005, 5064014),  # 17112
    (5061003, 5063004, 5064008),  # 17301
    (5061005, 5063005, 5064010),  # 17302
    (5062005, 5064009, 5064016),  # 17304
    (5062006, 5064013, 5064014),  # 17305
    (5062007, 5064012, 5064015),  # 17306
    (5062007, 5063004, 5064004),  # 17307
    (5063005, 5064008, 5064009),  # 17308
    (5061003, 5062005, 5064013),  # 17311
    (5061005, 5062006, 5064015),  # 17312
    (5061001, 5062001, 5063001),  # 20210001
)))


def recommended_charms(unit: dict | None, titles: tuple[str, ...]) -> tuple[str, ...]:
    """Match the confirmed leader and an entire known three-card offer by canonical name."""
    role = unit.get('role') if unit else None
    if not role or len(titles) != 3:
        return ()
    charms = tuple(_CHARMS.get(title, (0, ())) for title in titles)
    if frozenset(item for item, _ in charms) not in _OFFERS:
        return ()
    return tuple(title for title, (_, roles) in zip(titles, charms) if role in roles)
