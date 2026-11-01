"""Battle Master's 2014 one-minute, out-of-combat comparison."""
from fastapi import HTTPException

from schemas.gameplay import FactVisibility, WorldFact
from services.battle_master_service import battle_master_level
from services.character_roster import CharacterRoster
from services.character_rest_service import advance_character_time_in_session
from services.dnd_rules import _normalize_class, get_effective_derived, get_incapacitating_reasons, normalize_conditions
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of, read
from services.world_state_service import advance_world_time, current_location_id

CHARACTERISTICS = {'str': '力量', 'dex': '敏捷', 'con': '体质', 'ac': '护甲等级',
    'hp_current': '当前生命值', 'class_levels': '总职业等级', 'fighter_levels': '战士职业等级'}
RELATIONS = {'higher': '高于你', 'equal': '与你相当', 'lower': '低于你', 'unknown': '尚无确定数据，无法判断'}


def require_observer(actor, session):
    if battle_master_level(actor) < 7:
        raise HTTPException(400, '了解敌人需要至少7级战斗大师。')
    if not session:
        raise HTTPException(409, '请进入战役后观察身边的生物。')
    if session.combat_active:
        raise HTTPException(409, '了解敌人需要在战斗外观察或互动至少1分钟。')
    if get_incapacitating_reasons(actor):
        raise HTTPException(400, '当前状态无法观察或互动。')


def _visible(entity, actor):
    return entity.visibility.scope == 'party' or (entity.visibility.scope == 'characters'
        and str(actor.id) in entity.visibility.character_ids)


def _present(data):
    return data.get('present', True) and not any(data.get(key, False) for key in ('hidden', 'dead', 'departed'))


def _world_target(entity, actor, session):
    location = current_location_id(session)
    if (not entity or entity.kind != 'npc' or not location or entity.location_id != location
            or not _visible(entity, actor) or not _present(entity.state)
            or str(entity.state.get('current_plane', plane_of(None, session))) != plane_of(actor, session)):
        return None
    return {'id': f'world:{entity.id}', 'entity_id': entity.id, 'name': entity.name,
        'actor': None, 'state': entity.state,
        'statistics': entity.statistics.model_dump() if entity.statistics else {}}


async def observation_targets(db, session, actor):
    location = current_location_id(session)
    targets = []
    for member in await CharacterRoster(db, session).present_party():
        if str(member.id) == str(actor.id) or plane_of(member, session) != plane_of(actor, session):
            continue
        member_location = (member.class_resources or {}).get('current_location_id', location)
        if member_location != location:
            continue
        targets.append({'id': f'character:{member.id}', 'entity_id': str(member.id), 'name': member.name,
            'actor': member, 'state': {}, 'statistics': None})
    state = read_gameplay_state(session)
    for entity in state.world.entities.values():
        target = _world_target(entity, actor, session)
        if target:
            targets.append(target)
    for enemy in (session.game_state or {}).get('enemies', []):
        # The encounter array may be left over from a finished fight. Only an
        # explicitly located, present creature can be observed outside combat.
        if (not location or enemy.get('location_id') != location or not _present(enemy)
                or enemy.get('hp_current', 0) <= 0 or plane_of(enemy, session) != plane_of(actor, session)):
            continue
        if enemy.get('visibility', 'party') not in ('party', 'public'):
            continue
        targets.append({'id': f"enemy:{enemy['id']}", 'entity_id': str(enemy['id']), 'name': enemy['name'],
            'actor': enemy, 'state': enemy, 'statistics': None})
    return targets


def _accessible(actor, target, method):
    source_conditions = normalize_conditions(actor.conditions or [])
    target_conditions = normalize_conditions(read(target['actor'], 'conditions', []) or [])
    state = target['state']
    if method == 'observe':
        return ('blinded' not in source_conditions and 'invisible' not in target_conditions
            and not state.get('invisible') and state.get('visible', True))
    return (state.get('can_interact', True) and not state.get('unresponsive')
        and not any(state.get(key) for key in ('unconscious', 'stunned', 'paralyzed', 'incapacitated'))
        and (target['statistics'] or {}).get('hp_current') != 0
        and (target['actor'] is None or not get_incapacitating_reasons(target['actor']))
        and not ('blinded' in source_conditions and 'deafened' in source_conditions))


def values_for(target):
    entity = target['actor']
    if entity is not None:
        derived = read(entity, 'derived', {}) or {}
        if not isinstance(entity, dict):
            derived = get_effective_derived(entity)
        values = {key: (read(entity, 'ability_scores', {}) or {}).get(key) for key in ('str', 'dex', 'con')}
        values.update(ac=derived.get('ac'), hp_current=read(entity, 'hp_current'))
        from services.wild_shape_service import active_form
        form = active_form(entity)
        if form:
            values.update({key: form[key] for key in ('str', 'dex', 'con')})
            values['hp_current'] = (read(entity, 'class_resources', {}) or {}).get('wild_shape_hp')
            values['ac'] = form['ac']
        levels = read(entity, 'class_levels')
        if levels is None:
            cls = read(entity, 'char_class')
            levels = {cls: read(entity, 'level', 0)} if cls else {}
    else:
        stats = target['statistics'] or {}
        values = {key: (stats.get('ability_scores') or {}).get(key) for key in ('str', 'dex', 'con')}
        values.update(ac=stats.get('ac'), hp_current=stats.get('hp_current'))
        levels = stats.get('class_levels')
    if levels is not None and (not isinstance(levels, dict) or any(
            isinstance(level, bool) or not isinstance(level, int) or level < 0 for level in levels.values())):
        levels = None
    values = {key: value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        for key, value in values.items()}
    values['class_levels'] = sum(levels.values()) if levels is not None else None
    values['fighter_levels'] = (sum(level for cls, level in levels.items() if _normalize_class(cls) == 'Fighter')
        if levels is not None else None)
    return values


async def observation_options(db, session, actor):
    require_observer(actor, session)
    targets = await observation_targets(db, session, actor)
    facts = read_gameplay_state(session).world.facts.values()
    reports = sorted((fact for fact in facts if fact.id.startswith(f'know-enemy:{actor.id}:')
        and fact.visibility.scope == 'characters' and str(actor.id) in fact.visibility.character_ids),
        key=lambda fact: (fact.updated_at_minute, fact.id), reverse=True)[:20]
    return {'targets': [{'id': target['id'], 'name': target['name'],
            'methods': [method for method in ('observe', 'interact') if _accessible(actor, target, method)]}
        for target in targets], 'characteristics': [{'id': key, 'label': label} for key, label in CHARACTERISTICS.items()],
        'reports': [{'id': fact.id, 'text': fact.text, 'minute': fact.updated_at_minute} for fact in reports]}


async def observe_enemy(db, session, actor, request):
    from services.exploration_activity_service import (activity_for, needs_activity_clock, begin_activity,
        advance_activity, activity_timing, finish_activity)
    activity = activity_for(session, actor.id, request.request_id, 'observation')
    try:
        require_observer(actor, session)
    except HTTPException:
        if activity and activity.phase in {'running', 'waiting'}:
            finish_activity(session, activity, reason='observer_invalid')
            return {'status': 'interrupted', **activity_timing(session, activity), 'comparisons': [],
                    'narration': '当前状态无法继续观察，已停止本次活动。'}
        raise
    if len(set(request.characteristics)) != 2:
        raise HTTPException(400, '请选择两个不同的比较项目。')
    target = next((row for row in await observation_targets(db, session, actor) if row['id'] == request.target_id), None)
    if not target or not _accessible(actor, target, request.method):
        if activity and activity.phase in {'running', 'waiting'}:
            finish_activity(session, activity, reason='target_unavailable')
            return {'status': 'interrupted', **activity_timing(session, activity), 'comparisons': [],
                    'narration': '目标已无法继续观察或互动，已停止本次活动。'}
        raise HTTPException(409, '目标不在当前可观察或可互动范围，请刷新后重新选择。')
    def continuous(state):
        if not request.target_id.startswith('world:'):
            return True
        current = _world_target(state.world.entities.get(target['entity_id']), actor, session)
        return current is not None and _accessible(actor, current, request.method)
    coordinated = needs_activity_clock(session, actor.id, request.request_id, 'observation')
    from services.long_casting_action_service import stop_casting_for_activity
    await stop_casting_for_activity(db, session, actor, activity='other_action')
    if coordinated:
        activity = begin_activity(session, actor, request_id=request.request_id, kind='observation', rounds=10,
            payload={'target_id': request.target_id, 'method': request.method, 'characteristics': request.characteristics})
        async def valid():
            current = next((item for item in await observation_targets(db, session, actor) if item['id'] == request.target_id), None)
            return current is not None and not get_incapacitating_reasons(actor) and _accessible(actor, current, request.method)
        activity = await advance_activity(db, session, activity, valid=valid,
            observing=True, observation_validator=continuous)
        timing = activity_timing(session, activity)
        if activity.phase == 'waiting':
            return {'status': 'awaiting_spell_completion', **timing, 'comparisons': [],
                    'narration': '同伴的施法已到结算时点，观察进度已保存；结算后可继续观察。'}
        if activity.phase != 'interrupted':
            finish_activity(session, activity)
    else:
        timing = advance_world_time(session, 1, source_action_id=request.request_id, observing=True,
            observation_validator=continuous)
        from services.condition_time_service import advance_encounter_condition_time
        await advance_encounter_condition_time(db, session, elapsed_rounds=timing['elapsed_minutes'] * 10)
        for member in await CharacterRoster(db, session).party():
            await advance_character_time_in_session(db, session, member, timing['elapsed_minutes'])
    current = next((row for row in await observation_targets(db, session, actor) if row['id'] == request.target_id), None)
    completed = (not timing['interrupted'] and timing['elapsed_minutes'] >= 1 and current is not None
        and not get_incapacitating_reasons(actor) and _accessible(actor, current, request.method))
    public_timing = {key: timing[key] for key in ('started_at_minute', 'elapsed_minutes', 'world_time_minutes',
                                                'elapsed_seconds', 'pending_activity') if key in timing}
    if not completed:
        return {'status': 'interrupted', **public_timing, 'comparisons': [],
            'narration': '观察或互动被打断，尚未获得比较结果。'}
    mine, theirs = values_for({'actor': actor}), values_for(current)
    comparisons = []
    for key in request.characteristics:
        value, baseline = theirs[key], mine[key]
        relation = ('unknown' if value is None or baseline is None else 'higher' if value > baseline
            else 'lower' if value < baseline else 'equal')
        comparisons.append({'characteristic': key, 'label': CHARACTERISTICS[key], 'relation': relation})
    text = f"了解敌人 · {current['name']}：" + '；'.join(f"{row['label']}{RELATIONS[row['relation']]}" for row in comparisons) + '。'
    state = read_gameplay_state(session)
    fact_id = f'know-enemy:{actor.id}:{request.request_id}'
    # Request IDs can be up to 100 characters, so use a stable bounded fact ID.
    from hashlib import sha256
    fact_id = f"know-enemy:{actor.id}:{sha256(fact_id.encode()).hexdigest()[:24]}"
    state.world.facts[fact_id] = WorldFact(id=fact_id, subject_id=current['entity_id'], text=text,
        visibility=FactVisibility(scope='characters', character_ids=[str(actor.id)]),
        source_action_id=request.request_id, updated_at_minute=timing['world_time_minutes'])
    write_gameplay_state(session, state)
    return {'status': 'completed', **public_timing, 'comparisons': comparisons, 'narration': text}
