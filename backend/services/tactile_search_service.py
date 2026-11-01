"""One paid search of an adjacent cell without a client-supplied target list.

This adjudicates exposed physical objects, not concealed items, secret doors,
contested hidden creatures or opening somebody's pack. Those need a separate
search/interaction adjudication. Darkness and invisibility alone are not hiding.
"""
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.physical_damage import TouchPosition, MendingContactPreparation
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.mending_contact_service import ContactContext, contact_at
from services.mending_target_service import locate_contact_object, _physical_items, _nodes

DIRECTIONS = {'here': (0, 0), 'north': (0, -1), 'northeast': (1, -1), 'east': (1, 0),
    'southeast': (1, 1), 'south': (0, 1), 'southwest': (-1, 1), 'west': (-1, 0), 'northwest': (-1, -1)}


def search_geometry(session, actor, combat, direction='here'):
    from services.world_state_service import current_location_id
    from services.weapon_bond_service import plane_of
    if combat:
        positions, width, height = combat.entity_positions or {}, 20, 12
    else:
        scene = read_gameplay_state(session).world.physical_scene
        if scene is None or (scene.scene, scene.location_id, scene.plane) != (
                session.current_scene, current_location_id(session), plane_of(actor, session)):
            raise HTTPException(409, '当前没有可信的站位，暂时无法按方向摸索。')
        positions = {key: point.model_dump() for key, point in scene.positions.items()}
        width, height = scene.width, scene.height
    try:
        origin = TouchPosition.model_validate(positions.get(str(actor.id)))
        dx, dy = DIRECTIONS[direction]
        point = TouchPosition(x=origin.x + dx, y=origin.y + dy, z=origin.z)
    except (ValidationError, KeyError):
        raise HTTPException(409, '当前方向没有可确认的触摸位置。') from None
    if width is not None and point.x >= width or height is not None and point.y >= height:
        raise HTTPException(409, '该方向超出当前场景范围。')
    # The private frame catches scene/plane/encounter transitions as well.
    anchor = contact_at(session, actor, key='search:anchor', holder_id=str(actor.id),
        combat_id=combat.id if combat else None, origin=origin, destination=point)
    return anchor


async def _object_keys(db, session):
    from services.character_roster import CharacterRoster
    keys = []
    for entity in read_gameplay_state(session).world.entities.values():
        if entity.physical_part:
            keys.append('part:' + entity.id)
        elif entity.kind in ('object', 'npc'):
            keys.append('world:' + entity.id)
    owners = [*await CharacterRoster(db, session).party(), *((session.game_state or {}).get('enemies') or [])]
    for owner in owners:
        equipment = owner.get('equipment', {}) if isinstance(owner, dict) else owner.equipment or {}
        for _, _, _, item, _ in _physical_items(equipment):
            if item.get('instance_id') and not item.get('physical_part_id'):
                keys.append('item:' + str(item['instance_id']))
    for entry in (session.game_state or {}).get('ground_items') or []:
        for _, item in _nodes(entry.get('item') or {}):
            if entry.get('status') == 'available' and item.get('instance_id') and not item.get('physical_part_id'):
                keys.append('item:' + str(item['instance_id']))
    return sorted(set(keys))


async def search_objects(db, session, actor, combat, req, *, user_id):
    from api.deps import assert_can_act
    from models import GameLog
    from services.combat_command_service import combat_receipt, replay_combat_response, remember_combat_response
    from services.combat_death_save_service import turn_token
    from services.long_casting_clock_service import world_tick
    from services.mending_touch_service import touch_block_reason
    from services.database_savepoint_service import transactional_savepoint
    key, payload = f'tactile-search:{req.request_id}', req.model_dump()
    await assert_can_act(session, user_id, actor.id, db, require_current_turn=False, allow_incapacitated=True)
    old = combat_receipt(session, key)
    if old:
        await assert_can_act(session, user_id, old.actor_character_id, db, require_current_turn=False, allow_incapacitated=True)
        return replay_combat_response(old, payload)
    if ((req.mode == 'combat') != bool(combat) or combat and (
            req.combat_id != str(combat.id) or req.expected_turn_token != turn_token(combat))
            or not combat and req.expected_world_tick != world_tick(session)):
        raise HTTPException(409, '场景或时段已变化，请刷新后重新摸索；本次未花费动作。')
    if reason := await touch_block_reason(db, session, actor, combat, user_id):
        raise HTTPException(409, reason)
    anchor = search_geometry(session, actor, combat, req.direction)
    async with transactional_savepoint(db):
        if combat:
            from services.combat_turn_state_service import get_turn_state, save_turn_state
            turn = get_turn_state(combat, actor.id)
            save_turn_state(combat, actor.id, {**turn, 'action_used': True})
            elapsed, interrupted = 0, False
        else:
            from services.exploration_interval_service import advance_exploration_interval
            timing = await advance_exploration_interval(db, session, key)
            elapsed, interrupted = timing['elapsed_rounds'] * 6, timing['interrupted']
        from services.combat_action_rules_service import action_blocking_reasons
        from services.banishment_world_service import present_in_scene
        interrupted = interrupted or bool(action_blocking_reasons(actor)) or not present_in_scene(actor, session)
        try:
            interrupted = interrupted or search_geometry(session, actor, combat, req.direction) != anchor
        except HTTPException:
            interrupted = True
        # Searching another adjacent cell does not erase still-valid knowledge
        # of the first one (e.g. two pieces needed for the same repair).
        from services.mending_contact_service import sync_contacts
        await sync_contacts(db, session)
        prior = read_gameplay_state(session).adjudication.mending_contacts.get(str(actor.id))
        found, contacts = [], list(prior.contacts) if prior and not interrupted else []
        if not interrupted:
            for identity in await _object_keys(db, session):
                probe = ContactContext(captured=[], probing=anchor.destination)
                try:
                    located = await locate_contact_object(db, session, actor, identity, contact_context=probe)
                except HTTPException as exc:
                    if exc.status_code not in (400, 409):
                        raise
                    continue
                # Sight must not turn this one-cell search into a nearby scan.
                matched = [row for row in probe.captured if probe.probes(row)]
                if not matched:
                    continue
                found.append(located.name)
                contacts.extend(row for row in matched if row not in contacts)
                if len(contacts) > 300:
                    raise HTTPException(409, '该处物件过多，暂时无法一次完成触摸检查；本次未保存动作消耗。')
        state = read_gameplay_state(session)
        state.adjudication.mending_contacts.pop(str(actor.id), None)
        if contacts:
            state.adjudication.mending_contacts[str(actor.id)] = MendingContactPreparation(purpose='search', contacts=contacts)
        write_gameplay_state(session, state, contact_grant_actor=str(actor.id))
        status = 'interrupted' if interrupted else 'found' if found else 'empty'
        narration = ('摸索时站位或行动条件已变化，未保留接触；已耗时间保留。' if interrupted else
            '在所选方向没有摸到可直接接触的物件。' if not found else '已摸到：' + '、'.join(found) + '。保持接触时，可选择其中可修补的破损。')
        result = {'request_id': req.request_id, 'status': status, 'found_objects': found,
            'elapsed_seconds': elapsed, 'narration': narration}
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration,
            visibility={'scope': 'characters', 'character_ids': [str(actor.id)]},
            dice_result={'type': 'tactile_search', 'request_id': req.request_id, 'actor_id': str(actor.id)}))
        remember_combat_response(session, key=key, combat_id=str(combat.id) if combat else 'exploration',
            actor_id=str(actor.id), payload=payload, response=result)
        return result
