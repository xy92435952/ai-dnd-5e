"""2014 Eldritch Knight features shared by durable combat commands."""
from services.dnd_rules import get_effective_derived

STRIKE_KEY = 'eldritch_strike_targets'


async def load_spell_sources(db, session, actor, enemies):
    """Load only the casters referenced by active saved spell conditions."""
    from models import Character
    durations = _read(actor, 'condition_durations', {}) or {}
    ids = {str(value.get('caster_id') or value.get('source_id')) for value in durations.values()
        if isinstance(value, dict) and (value.get('caster_id') or value.get('source_id'))}
    result = {}
    for source_id in ids:
        source = next((enemy for enemy in enemies or [] if str(enemy.get('id')) == source_id), None)
        if source is None:
            source = await db.get(Character, source_id)
            if source is not None and str(getattr(source, 'session_id', None)) != str(session.id):
                source = None
        if source is not None:
            result[source_id] = source
    return result


def consume_repeat_save_strike(spell_sources, metadata, combat, target_id):
    source_id = str(metadata.get('caster_id') or metadata.get('source_id') or '')
    return consume_eldritch_strike((spell_sources or {}).get(source_id), combat, target_id)


def _read(character, key, default=None):
    return character.get(key, default) if isinstance(character, dict) else getattr(character, key, default)


def _write_durations(character, value):
    if isinstance(character, dict):
        character['condition_durations'] = value
    else:
        character.condition_durations = value


def record_eldritch_strike(character, combat, target_id):
    """Expire on the end of the source's next turn, also for off-turn hits."""
    if not combat or not get_effective_derived(character).get('subclass_effects', {}).get('eldritch_strike'):
        return
    actor_id = str(_read(character, 'id'))
    active_id = str(combat.turn_order[combat.current_turn_index or 0]['character_id'])
    durations = dict(_read(character, 'condition_durations', {}) or {})
    previous = durations.get(STRIKE_KEY, {})
    targets = dict(previous.get('targets', {})) if previous.get('combat_id') == str(combat.id) else {}
    targets[str(target_id)] = 2 if actor_id == active_id else 1
    durations[STRIKE_KEY] = {'combat_id': str(combat.id), 'targets': targets}
    _write_durations(character, durations)


def tick_eldritch_strikes(durations, elapsed_turn_ends=1):
    """Called only on the source's end-turn (or elapsed-time cleanup)."""
    mark = durations.get(STRIKE_KEY)
    if not mark:
        return durations
    targets = {key: turns - elapsed_turn_ends for key, turns in mark.get('targets', {}).items() if turns > elapsed_turn_ends}
    if targets:
        durations[STRIKE_KEY] = {**mark, 'targets': targets}
    else:
        durations.pop(STRIKE_KEY, None)
    return durations


def consume_eldritch_strike(character, combat, target_id):
    if not character or not combat:
        return False
    durations = dict(_read(character, 'condition_durations', {}) or {})
    mark = durations.get(STRIKE_KEY, {})
    if mark.get('combat_id') != str(combat.id) or not mark.get('targets', {}).get(str(target_id)):
        return False
    targets = dict(mark['targets'])
    targets.pop(str(target_id))
    if targets:
        durations[STRIKE_KEY] = {**mark, 'targets': targets}
    else:
        durations.pop(STRIKE_KEY, None)
    _write_durations(character, durations)
    return bool(get_effective_derived(character).get('subclass_effects', {}).get('eldritch_strike'))


def war_magic_error(character, turn_state):
    effects = get_effective_derived(character).get('subclass_effects', {})
    if not effects.get('war_magic'):
        return '战争魔法需要至少7级奥法骑士。'
    if not turn_state.get('war_magic_ready'):
        return '请先用动作施放戏法；18级后也可用动作施放其他法术。'
    if turn_state.get('bonus_action_used'):
        return '本回合附赠动作已使用。'
    return None


def record_war_magic(character, turn_state, *, is_cantrip, action_cost):
    effects = get_effective_derived(character).get('subclass_effects', {})
    if action_cost == 'action' and effects.get('war_magic') and (is_cantrip or effects.get('improved_war_magic')):
        turn_state['war_magic_ready'] = True
    return turn_state
