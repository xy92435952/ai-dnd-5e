"""One opening for the next attack by someone other than its source."""
from copy import deepcopy

from models import Character
from services.combat_source_maneuver_service import _get, _write, _apply_source_effect

EFFECT = 'distracting_attack'
CONDITION = 'distracted'
REASON = 'distracting strike: another attacker'


def apply_distracting(target, *, source_id, combat):
    _apply_source_effect(target, source_id=source_id, combat=combat, effect=EFFECT)


def eligible_sources(target, attacker_id, *, combat=None):
    if attacker_id is None:
        return []
    mark = (_get(target, 'condition_durations', {}) or {}).get(EFFECT) or {}
    if not mark:
        return []
    if combat is not None and mark.get('combat_id') != str(combat.id):
        return []
    return [source for source, lifetime in mark.get('sources', {}).items()
            if str(source) != str(attacker_id) and lifetime.get('turn_starts', 0) > 0]


async def distracting_advantage(db, *, target_id, attacker_id, enemies, combat=None):
    target = next((e for e in enemies if str(e.get('id')) == str(target_id)), None)
    if target is None:
        target = await db.get(Character, target_id)
    return bool(eligible_sources(target, attacker_id, combat=combat))


async def consume_distracting(db, *, target_id, attacker_id, enemies, session, combat=None, snapshot=None):
    """Call only at a real roll, within the command transaction (misses count).

    Each eligible instance's next-attack event is fulfilled at once: multiple
    openings never bank advantage for later attacks. The attacker's own stays.
    """
    target = next((e for e in enemies if str(e.get('id')) == str(target_id)), None)
    enemy = target is not None
    if not enemy:
        target = await db.get(Character, target_id)
    if not consume_target_distracting(target, attacker_id, combat=combat):
        return False
    if enemy and session is not None:
        _write(session, 'game_state', {**(session.game_state or {}), 'enemies': enemies})
    if snapshot is not None and snapshot is not target:
        snapshot.update(conditions=deepcopy(_get(target, 'conditions', [])),
            condition_durations=deepcopy(_get(target, 'condition_durations', {})))
    return True


def consume_target_distracting(target, attacker_id, *, combat=None):
    sources = eligible_sources(target, attacker_id, combat=combat)
    if not sources:
        return False
    durations = deepcopy(_get(target, 'condition_durations', {}) or {})
    mark = durations[EFFECT]
    remaining = {key: value for key, value in mark['sources'].items() if key not in sources}
    if remaining:
        durations[EFFECT] = {**mark, 'sources': remaining,
            'source_order': [key for key in mark.get('source_order', []) if key in remaining]}
    else:
        durations.pop(EFFECT)
        _write(target, 'conditions', [c for c in (_get(target, 'conditions', []) or []) if c != CONDITION])
    _write(target, 'condition_durations', durations)
    return True


async def apply_distracting_hit(db, *, session, combat, pending, enemies, target_state):
    maneuver = pending.get('maneuver') or {}
    target = next((e for e in enemies if str(e.get('id')) == str(pending['target_id'])), None)
    if target is None:
        target = await db.get(Character, pending['target_id'])
    apply_distracting(target, source_id=maneuver['source_id'], combat=combat)
    if target_state is not None:
        target_state.update(conditions=deepcopy(_get(target, 'conditions', [])),
            condition_durations=deepcopy(_get(target, 'condition_durations', {})))
    return {'name': 'distracting', 'condition': CONDITION,
        'narration': '扰乱攻击制造破绽：在你下一回合开始前，其他角色对目标的下一次攻击具有优势。'}
