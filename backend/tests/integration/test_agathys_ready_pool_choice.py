"""A self ward's recipient choice pauses its distinct Ready movement parent."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME as READY_FRAME
from services.combat_temporary_hp_choice_service import KEY, FRAME
from services.dnd_rules import calc_derived
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


def old_pool_state(caster):
    # Releasing an instantaneous Ready spell ends its separate concentration hold.
    resources = {key: value for key, value in caster.class_resources.items() if key != '_concentration_instance'}
    return deepcopy(resources), deepcopy(caster.conditions), deepcopy(caster.condition_durations)


async def release_agathys(client, db, battle, turn_intent, *, previous=3):
    session, caster, combat, headers, _, mover = battle
    spell_name = next(name for name, spell in SPELL_REGISTRY.items()
        if spell.get('name_en') == 'Armor of Agathys')
    caster.char_class, caster.subclass, caster.level = 'Warlock', None, 1
    caster.known_spells = [spell_name]
    caster.derived = calc_derived('Warlock', 1, caster.ability_scores)
    caster.spell_slots = {'1st': 3}
    caster.class_resources = {'temporary_hp': previous, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 20, 'armor_of_agathys_spell_level': 4}
    caster.conditions = ['armor_of_agathys']
    caster.condition_durations = {'armor_of_agathys': 7}
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 8, 'y': 5}}
    await db.commit()
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'spell_name': spell_name, 'spell_level': 1,
        'expected_turn_token': f'1:0:{caster.id}'}
    declared = await client.post(url + '/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    await db.refresh(caster)
    assert caster.spell_slots == {'1st': 2} and caster.class_resources['temporary_hp'] == previous
    advanced = await client.post(url + '/end-turn', headers=headers, json=await turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
    await db.refresh(caster)
    old = old_pool_state(caster)
    move = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{mover.id}', 'request_id': str(uuid4())}
    triggered = await client.post(url + '/move', headers=headers, json=move)
    assert triggered.status_code == 200 and triggered.json()['pending_movement'], triggered.text
    prompt = triggered.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_spell'
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell'}
    waiting = await client.post(url + '/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][caster.id][KEY]
    assert prompt['trigger'] == 'temporary_hp_choice' and prompt['movement_owner_id'] == mover.id
    assert prompt['reactor_character_id'] == prompt['target_id'] == caster.id
    assert READY_FRAME not in str(snapshot) and FRAME not in str(snapshot)
    return url, move, release, prompt, old


@pytest.mark.parametrize('previous', [3, 5, 20])
@pytest.mark.parametrize('replace', [False, True])
async def test_ready_self_ward_choice_resumes_other_movers_original_request_once(
        client, db_session, shield_battle, combat_turn_intent, previous, replace):
    session, caster, combat, headers, _, mover = shield_battle
    url, move, release, prompt, old = await release_agathys(
        client, db_session, shield_battle, combat_turn_intent, previous=previous)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    assert old_pool_state(caster) == old
    assert caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert PENDING_MOVE in combat.turn_states[mover.id]
    waiting = await client.post(url + '/move', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    request = {'character_id': caster.id, 'combat_id': combat.id, 'target_id': caster.id,
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'temporary_hp_replace' if replace else 'decline'}
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert not result.json()['pending_movement'], result.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result.json()
    moved = result.json()['movement_result']
    replay_move = await client.post(url + '/move', headers=headers, json=move)
    assert replay_move.status_code == 200, replay_move.text
    # Each receipt keeps its own viewer: caster choices can see their Ready details,
    # while the different mover's receipt must redact those details.
    public_moved = replay_move.json()
    assert {key: value for key, value in public_moved.items() if key != 'combat'} == {
        key: value for key, value in moved.items() if key != 'combat'}
    assert (await client.post(url + '/move', headers=headers, json=move)).json() == public_moved
    assert 'condition_text' in moved['combat']['turn_states'][caster.id]['ready_action_resolved']
    assert 'condition_text' not in public_moved['combat']['turn_states'][caster.id]['ready_action_resolved']
    assert moved['movement_used'] == 1 and moved['entity_positions'][mover.id] == {'x': 7, 'y': 5}
    assert moved['ready_action_results'][0]['target_id'] == caster.id
    assert moved['ready_action_results'][0]['target_name'] == caster.name
    assert moved['ready_action_results'][0]['target_state']['temporary_hp_choice'] == ('replace' if replace else 'keep')
    replay_release = await client.post(url + '/reaction', headers=headers, json=release)
    assert replay_release.status_code == 200 and not replay_release.json()['pending_movement'], replay_release.text
    await db_session.refresh(caster)
    await db_session.refresh(mover)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2} and mover.class_resources.get('temporary_hp', 0) == 0
    if replace:
        assert caster.class_resources['temporary_hp'] == caster.class_resources['armor_of_agathys_damage'] == 5
        assert caster.class_resources['armor_of_agathys_spell_level'] == 1
        assert caster.condition_durations['armor_of_agathys'] == 600
    else:
        assert old_pool_state(caster) == old
    assert READY_FRAME not in combat.turn_states[caster.id]
    assert KEY not in combat.turn_states[caster.id] and FRAME not in combat.turn_states[caster.id]
    assert PENDING_MOVE not in combat.turn_states[mover.id]


@pytest.mark.parametrize('when', ['before', 'after'])
async def test_ready_pool_choice_commit_fault_preserves_paid_parent_and_exact_receipts(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, when):
    from sqlalchemy.ext.asyncio import AsyncSession
    _, caster, combat, headers, _, mover = shield_battle
    caster_id, mover_id = caster.id, mover.id
    url, move, release, prompt, old = await release_agathys(
        client, db_session, shield_battle, combat_turn_intent, previous=20)
    await db_session.refresh(combat)
    waiting_states = deepcopy(combat.turn_states)
    waiting_positions = deepcopy(combat.entity_positions)
    request = {'character_id': caster_id, 'combat_id': combat.id, 'target_id': caster_id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'temporary_hp_replace'}
    original = AsyncSession.commit

    async def fail(db):
        if when == 'after':
            await original(db)
        raise RuntimeError('Ready Agathys choice commit fault')

    monkeypatch.setattr(AsyncSession, 'commit', fail)
    with pytest.raises(RuntimeError, match='Ready Agathys choice commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(AsyncSession, 'commit', original)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    if when == 'before':
        assert old_pool_state(caster) == old
        assert KEY in combat.turn_states[caster_id] and FRAME in combat.turn_states[caster_id]
        assert PENDING_MOVE in combat.turn_states[mover_id]
        assert combat.turn_states == waiting_states
        assert combat.entity_positions == waiting_positions
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    moved = await client.post(url + '/move', headers=headers, json=move)
    assert moved.status_code == 200 and not moved.json()['pending_movement'], moved.text
    assert moved.json()['movement_used'] == 1
    assert moved.json()['entity_positions'][mover_id] == {'x': 7, 'y': 5}
    assert (await client.post(url + '/move', headers=headers, json=move)).json() == moved.json()
    released = await client.post(url + '/reaction', headers=headers, json=release)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    assert (await client.post(url + '/reaction', headers=headers, json=release)).json() == released.json()
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    assert caster.class_resources['temporary_hp'] == caster.class_resources['armor_of_agathys_damage'] == 5
    assert caster.class_resources['armor_of_agathys_spell_level'] == 1
    assert caster.condition_durations['armor_of_agathys'] == 600
    assert KEY not in combat.turn_states[caster_id] and FRAME not in combat.turn_states[caster_id]
    assert READY_FRAME not in combat.turn_states[caster_id] and PENDING_MOVE not in combat.turn_states[mover_id]
