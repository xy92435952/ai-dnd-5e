"""Nested Ready spell waits finish the paid cast and every saved movement parent."""
import asyncio
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_ready_move_defenses import (  # noqa: F401
    maneuver_battle, trip_battle, battle, setup_chain, answer,
)
from tests.integration.test_ray_concentration import configure_ward
from tests.integration.test_banishment_ray_defense import saved_ray
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


def find_rays(value):
    if isinstance(value, dict):
        if value.get('rays'):
            return value['rays']
        return next((found for item in value.values() if (found := find_rays(item))), None)
    if isinstance(value, list):
        return next((found for item in value if (found := find_rays(item))), None)
    return None


async def stage(client, db, fixture, dice, family, phase):
    session, combat, hero, carrier, headers, *_ = fixture
    url, root, endpoint, ward, source, ready_actor, _, damage = await setup_chain(client, db, fixture,
        root_kind='maneuver' if family == 'maneuver' else 'normal', reenter=family == 'deep')
    if phase == 'ray':
        await configure_ward(db, ward)
        ward.known_spells = []
        set_character_control(session, ward, user_id=session.user_id)
        state = deepcopy(session.game_state)
        caster = next(e for e in state['enemies'] if e['id'] == source)
        caster.update(known_spells=['灼热射线'], spell_slots={'2nd': 1},
            concentration=build_ready_spell_concentration_name('灼热射线'))
        session.game_state = state
        ready = build_ready_spell_payload(actor_id=source, actor_name=caster['name'], target_id=ward.id,
            target_name=ward.name, spell_name='灼热射线', spell_level=2,
            slot_already_consumed=True, slot_key='2nd', slots_remaining=1)
        ready['character_level'] = caster['level']
        combat.turn_states = {**combat.turn_states, source: {'action_used': True, 'ready_action': ready}}
        await db.commit()
    dice(d20=[15, 1] if phase == 'ray' else [10], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    for entity in (session, combat, ward):
        await db.refresh(entity)
    key = 'pending_indomitable' if phase == 'ray' else 'pending_attack_reaction'
    prompt = deepcopy(combat.turn_states[ward.id][key])
    mover = hero if family == 'deep' else ready_actor
    assert combat.turn_states[mover.id]['pending_movement_continuation']['depth'] == (2 if family == 'deep' else 1)
    return dict(url=url, root=root, endpoint=endpoint, ward=ward, source=source, mover=mover,
        key=key, prompt=prompt, hp=ward.hp_current, slots=deepcopy(ward.spell_slots), damage=damage,
        ray=deepcopy(saved_ray(combat.turn_states, source, 'ready_enemy')) if phase == 'ray' else None)


@pytest.mark.parametrize('family', ['normal', 'maneuver', 'deep'])
@pytest.mark.parametrize('phase', ['shield', 'ray'])
@pytest.mark.parametrize('gone', ['source', 'target', 'mover'])
async def test_nested_paid_spell_finishes_or_cancels_only_unresolved_work(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, family, phase, gone):
    session, combat, _, _, headers, *_ = maneuver_battle
    case = await stage(client, db_session, maneuver_battle, combat_server_dice, family, phase)
    ward = case['ward']
    if gone == 'source':
        state = deepcopy(session.game_state)
        enemy = next(e for e in state['enemies'] if e['id'] == case['source'])
        enemy['class_resources'] = {**(enemy.get('class_resources') or {}), 'banishment': {
            'combat_id': str(combat.id), 'cast_id': 'saved-away', 'status': 'active'}}
        session.game_state = state
        gone_id = case['source']
        await db_session.commit()
    else:
        participant = ward if gone == 'target' else case['mover']
        gone_id = participant.id
        await mark_absent(db_session, session, combat, participant)
        if phase == 'ray' and gone == 'target':
            ward.concentration = None
            await db_session.commit()
    await remove_position(db_session, combat, gone_id)
    if phase == 'ray' and gone == 'mover':
        combat_server_dice(d20=[15], damage=[5])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id][case['key']]
    assert 'continuation' not in prompt
    body = answer(combat, ward, prompt, 'decline' if phase == 'ray' else 'shield')
    a, b = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not any(result.get(key) for key in ('pending_movement', 'pending_save', 'pending_defense'))
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert gone_id not in combat.entity_positions
    assert ward.hp_current == case['hp'] - (20 if phase == 'ray' and gone == 'mover' else 0)
    if phase == 'ray':
        rays = find_rays(result)
        assert rays and rays[0]['attack_roll'] == case['ray']['attack_roll']
        assert rays[0]['damage'] == 10 and sum(r['damage'] for r in rays) == (30 if gone == 'mover' else 10)
        assert ward.class_resources['indomitable_remaining'] == 3
        assert ward.spell_slots == case['slots']
    else:
        assert ward.spell_slots['1st'] == case['slots']['1st'] - (1 if gone == 'mover' else 0)
    caster = next(e for e in session.game_state['enemies'] if e['id'] == case['source'])
    assert caster['spell_slots'] == ({'2nd': 1} if phase == 'ray' else {'1st': 2})
    assert combat.turn_states[case['source']]['reaction_used']
    assert not any(s.get('pending_movement_continuation') or s.get('pending_ready_spell_hit') for s in combat.turn_states.values())
    before = deepcopy(combat.entity_positions), deepcopy(combat.turn_states)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    for route, request in [(case['endpoint'], case['root']), ('/reaction', body)]:
        old = await client.post(case['url']+route, headers=headers, json=request)
        assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_movement'), old.text
        if phase == 'ray':
            assert find_rays(old.json()) == rays
    if family == 'maneuver':
        old = await client.post(case['url']+'/damage-roll', headers=headers, json=case['damage'])
        assert old.status_code == 200 and not old.json().get('pending_movement'), old.text
    await db_session.refresh(combat)
    assert (combat.entity_positions, combat.turn_states) == before
