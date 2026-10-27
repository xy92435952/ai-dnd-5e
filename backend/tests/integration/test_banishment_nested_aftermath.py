"""Paid opportunity injuries return through saved Ready movement parents on absence."""
import asyncio
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from services.character_control_service import set_character_control
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from tests.integration.test_ready_move_defenses import (  # noqa: F401
    maneuver_battle, trip_battle, battle, setup_chain, add_opportunity_enemy, answer,
)
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration
CASES = [(family, who) for family in ['normal', 'maneuver', 'deep']
    for who in ['victim', 'outer', 'source'] if not (family == 'deep' and who == 'outer')]


async def stage(client, db, fixture, dice, family):
    session, combat, hero, carrier, headers, _, _ = fixture
    url, root, endpoint, _, spell_source, ready_actor, _, damage = await setup_chain(client, db, fixture,
        root_kind='maneuver' if family == 'maneuver' else 'normal', reenter=family == 'deep')
    enemy = await add_opportunity_enemy(db, fixture)
    victim = hero if family == 'deep' else ready_actor
    victim.level, victim.subclass, victim.concentration = 9, 'Champion', 'Bless'
    victim.derived = {**calc_derived('Fighter', 9, victim.ability_scores, 'Champion'), 'base_speed': 60, 'hp_max': 60}
    victim.hp_current = 60
    victim.class_resources = {**victim.class_resources, 'indomitable_remaining': 1}
    set_character_control(session, victim, user_id=session.user_id)
    combat.turn_states = {**combat.turn_states, spell_source: {}}
    position = combat.entity_positions[victim.id]
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 4, 'y': 4} if family == 'deep'
        else {'x': position['x'] + 1, 'y': position['y'] + 1}}
    await db.commit()
    dice(d20=[18, 1], damage=[3])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert 'pending_hit' not in first.text and 'outer_frames' not in first.text
    for item in (session, combat, victim):
        await db.refresh(item)
    pending = deepcopy(combat.turn_states[victim.id]['pending_indomitable'])
    assert pending['continuation']['source'] == 'incoming_hit'
    frame = combat.turn_states[victim.id]['pending_movement_continuation']
    assert frame['depth'] == (2 if family == 'deep' else 1)
    return dict(url=url, root=root, endpoint=endpoint, damage=damage, pending=pending, victim=victim,
        outer=carrier if family == 'maneuver' else hero, enemy=enemy['id'], headers=headers,
        hp=victim.hp_current, states=deepcopy(combat.turn_states), first=first.json())


async def leave(db, fixture, case, who, replaced):
    session, combat, *_ = fixture
    victim = case['victim']
    if who == 'source':
        await db.refresh(session)
        state = deepcopy(session.game_state)
        enemy = next(e for e in state['enemies'] if e['id'] == case['enemy'])
        enemy['class_resources'] = {**(enemy.get('class_resources') or {}), 'banishment': {
            'combat_id': str(combat.id), 'cast_id': 'saved-away', 'status': 'active'}}
        session.game_state = state
        gone_id = case['enemy']
        await db.commit()
    else:
        gone = victim if who == 'victim' else case['outer']
        await mark_absent(db, session, combat, gone)
        gone_id = gone.id
    await remove_position(db, combat, gone_id)
    if replaced:
        await db.refresh(session)
        await set_concentration_with_cleanup(db, session, victim, 'Web')
        await db.commit()
    return gone_id


@pytest.mark.parametrize('family,who', CASES)
@pytest.mark.parametrize('replaced', [False, True])
async def test_nested_opportunity_concentration_closes_original_frames_without_replaying_paid_step(client,
        db_session, maneuver_battle, combat_server_dice, monkeypatch, family, who, replaced):
    session, combat, _, _, headers, *_ = maneuver_battle
    case = await stage(client, db_session, maneuver_battle, combat_server_dice, family)
    gone_id = await leave(db_session, maneuver_battle, case, who, replaced)
    victim = case['victim']
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    prompt = (await client.get(case['url'], headers=headers)).json()['turn_states'][victim.id]['pending_indomitable']
    assert 'continuation' not in prompt
    if replaced:
        assert not prompt['options'] and prompt['cancelled_action'] == 'concentration'
    body = answer(combat, victim, prompt, 'indomitable' if replaced else 'decline')
    a, b = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not result.get('pending_save') and not result.get('pending_movement')
    check = result['concentration_check']
    assert check['d20'] == case['pending']['save_result']['d20']
    assert bool(check.get('cancelled')) is replaced
    for item in (victim, combat):
        await db_session.refresh(item)
    assert victim.hp_current == case['hp'] and victim.concentration == ('Web' if replaced else None)
    assert victim.class_resources['indomitable_remaining'] == 1
    assert gone_id not in combat.entity_positions
    assert all(not s.get('pending_movement_continuation') and not s.get('pending_indomitable') for s in combat.turn_states.values())
    for actor_id, state in case['states'].items():
        assert combat.turn_states[actor_id].get('reaction_used') == state.get('reaction_used')
    snapshot = deepcopy(combat.entity_positions), deepcopy(combat.turn_states)
    roots = [(case['endpoint'], case['root']), ('/reaction', body)]
    if family == 'maneuver':
        roots.append(('/damage-roll', case['damage']))
    for route, original in roots:
        old = await client.post(case['url']+route, headers=headers, json=original)
        assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_movement'), old.text
    await db_session.refresh(combat)
    assert (combat.entity_positions, combat.turn_states) == snapshot
