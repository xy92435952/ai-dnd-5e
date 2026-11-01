"""Command-time hooks and read-only public projection for the staged spell."""
from copy import deepcopy

from services.combat_banishment_service import (
    LEDGER_KEY, SPELL_NAMES, advance_banishments, end_banishments_for_caster,
    retry_banishment_returns, is_banished,
)


def public_banishments(combat):
    result = {}
    for cast in ((combat.grid_data or {}).get(LEDGER_KEY) or {}).get('casts', {}).values():
        for target_id, record in cast['targets'].items():
            if record['status'] in {'active', 'departed', 'return_pending'}:
                result[target_id] = {'status': record['status'],
                    'rounds_remaining': max(0, cast['start']['round'] + 10 - (combat.round_number or 1)) if record['status'] == 'active' else 0,
                    'native_plane_assumed': record['native_plane_assumed']}
    return result


def _log_events(db, session, events):
    if not events:
        return
    from models import GameLog
    labels = {'returned': '已返场', 'departed': '已完整放逐至原生位面', 'return_pending': '法术已结束，等待可用返场空格'}
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content='放逐结算：' + '；'.join(labels.get(row['status'], row['status'])
            for cast in events for row in cast['targets']),
        dice_result={'banishment_events': events}))


async def on_banishment_turn_start(db, session, combat):
    if not (getattr(combat, 'grid_data', None) or {}).get(LEDGER_KEY):
        return
    events = await advance_banishments(db, session=session, combat=combat)
    events.extend(await retry_banishment_returns(db, session=session, combat=combat, at_turn_start=True))
    _log_events(db, session, events)


async def on_banishment_concentration_end(db, session, caster_id, spell_name, *, characters, enemies, spell_identity=None):
    from services.spell_effect_identity_service import same_effect_spell
    metadata = {'spell_name': spell_name, **({'spell_identity': spell_identity} if spell_identity is not None else {})}
    if spell_name is not None and not same_effect_spell(metadata, {'spell_name': 'Banishment'}) and str(spell_name).casefold() not in SPELL_NAMES:
        return []
    from services.banishment_continuation_service import advance_world_banishments, world_banishment_updates, LEDGER as WORLD_LEDGER
    if (session.game_state or {}).get(WORLD_LEDGER):
        from sqlalchemy.orm.attributes import flag_modified
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    world_events = await advance_world_banishments(db, session, end_caster_id=caster_id)
    _log_events(db, session, world_events)
    world_updates = await world_banishment_updates(db, session, world_events)
    if not any(is_banished(entity) for entity in [*characters, *enemies]):
        return world_updates
    from sqlalchemy import select
    from models import CombatState
    from sqlalchemy.orm.attributes import flag_modified
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id))
    if not isinstance(combat, CombatState) or not (combat.grid_data or {}).get(LEDGER_KEY):
        return world_updates
    # Preserve damage/HP writes held in the caller's enemy references.
    session.game_state = {**(session.game_state or {}), 'enemies': enemies}
    flag_modified(session, 'game_state')
    events = await end_banishments_for_caster(db, session=session, combat=combat,
        caster_id=caster_id, reason='concentration_lost')
    _log_events(db, session, events)
    latest = {str(e['id']): e for e in (session.game_state or {}).get('enemies', [])}
    for enemy in enemies:
        fresh = latest.get(str(enemy.get('id')))
        if fresh is not None and fresh is not enemy:
            enemy.clear()
            enemy.update(deepcopy(fresh))
    updates = world_updates
    public = public_banishments(combat)
    for cast in events:
        for row in cast['targets']:
            entity = latest.get(row['target_id']) or next((c for c in characters if str(c.id) == row['target_id']), None)
            if entity is not None:
                from services.combat_core_spell_service import field
                updates.append({'target_id': row['target_id'], 'banishment_status': row['status'],
                    'banishment': public.get(row['target_id']),
                    'conditions': field(entity, 'conditions', []) or [],
                    'condition_durations': field(entity, 'condition_durations', {}) or {},
                    'class_resources': {key: value for key, value in (field(entity, 'class_resources', {}) or {}).items()
                        if not isinstance(entity, dict) or key not in {'native_plane', 'current_plane', 'current_location_id', 'condition_sources', '_condition_time_bookmarks'}}})
    return updates
