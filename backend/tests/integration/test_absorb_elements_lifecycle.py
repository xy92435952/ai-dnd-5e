"""Real reaction, extra attack, turn commands and reconnect share one spell clock."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_authoritative_turn_commands import turn_battle  # noqa: F401
from tests.integration.test_active_damage_reactions import (
    damage_battle, hit_battle, active_battle, protection_battle, incoming_battle, roll_damage, choice,
)  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def absorb_battle(db_session, damage_battle):
    session, _, combat, _, ward, actor, body = damage_battle
    actor.concentration, ward.concentration = None, None
    actor.known_spells, actor.spell_slots = ['Absorb Elements'], {'1st': 3}
    ward.class_resources = {'indomitable_remaining': 0, 'superiority_dice_remaining': 0}
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    set_character_control(session, ward, user_id=session.user_id)
    combat.turn_order = [{'character_id': actor.id, 'name': actor.name},
        {'character_id': ward.id, 'name': ward.name}]
    combat.current_turn_index = 0
    body['expected_turn_token'] = turn_token(combat)
    await db_session.commit()
    return damage_battle


async def end_turn(client, db, battle, *, delay=False):
    session, _, combat, headers, _, _, _ = battle
    await db.refresh(combat)
    request = {'request_id': str(uuid4()), 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat)}
    url = f'/game/combat/{session.id}/' + ('delay-turn' if delay else 'end-turn')
    result = await client.post(url, headers=headers, json=request)
    assert result.status_code == 200, result.text
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert (await client.post(url, headers=headers, json=request)).json() == result.json()
    assert (await client.get(f'/game/combat/{session.id}', headers=headers)).json() == snapshot
    return result.json()


async def cast_from_retaliation(client, db, battle, dice):
    session, _, combat, headers, _, actor, _ = battle
    dice(d20=[15], damage=[1])
    waiting, root_request = await roll_damage(client, battle)
    assert waiting['pending_retaliation']
    prompt = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()['turn_states'][actor.id]['pending_attack_reaction']
    answer = choice(actor, combat, prompt, 'absorb_elements')
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db.refresh(actor)
    saved = deepcopy(actor.class_resources)
    assert saved['absorb_elements']['eligible_turn_token'] is None
    assert 'cold_resistance' in actor.conditions
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    await db.refresh(actor)
    assert actor.class_resources == saved
    return answer, root_request


@pytest.mark.parametrize('mode', ['hit', 'unused', 'delay', 'end_combat'])
async def test_real_cast_waits_through_extra_attack_then_activates_once_next_turn(client, db_session,
        absorb_battle, combat_server_dice, mode):
    session, _, combat, headers, _, actor, body = absorb_battle
    await cast_from_retaliation(client, db_session, absorb_battle, combat_server_dice)
    first_cast = deepcopy(actor.class_resources['absorb_elements'])
    body['request_id'] = str(uuid4())
    second, _ = await roll_damage(client, absorb_battle)
    assert not second['pending_save']
    assert all(part['damage_type'] != 'cold' for part in second['damage_components'])
    await db_session.refresh(actor)
    assert actor.class_resources['absorb_elements'] == first_cast
    if mode == 'end_combat':
        ended = await client.post(f'/game/combat/{session.id}/end', headers=headers)
        assert ended.status_code == 200, ended.text
        await db_session.refresh(actor)
        assert 'absorb_elements' not in actor.class_resources and 'cold_resistance' not in actor.conditions
        return
    await end_turn(client, db_session, absorb_battle)
    await db_session.refresh(actor)
    assert 'cold_resistance' in actor.conditions  # A same-turn cast survives its own end.
    await end_turn(client, db_session, absorb_battle)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert 'cold_resistance' not in actor.conditions
    assert actor.class_resources['absorb_elements']['eligible_turn_token'] == turn_token(combat)
    if mode in {'unused', 'delay'}:
        await end_turn(client, db_session, absorb_battle, delay=mode == 'delay')
        await db_session.refresh(actor)
        assert 'absorb_elements' not in actor.class_resources
        return
    body.update(request_id=str(uuid4()), expected_turn_token=turn_token(combat))
    third, request = await roll_damage(client, absorb_battle)
    assert len([part for part in third['damage_components'] if part['damage_type'] == 'cold']) == 1
    await db_session.refresh(actor)
    assert 'absorb_elements' not in actor.class_resources
    if third['pending_retaliation']:
        result = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
            json=choice(actor, combat, third['reaction_prompt'], 'decline'))
        assert result.status_code == 200 and not result.json()['pending_save'], result.text
    root = (await client.post(f'/game/combat/{session.id}/damage-roll', headers=headers, json=request)).json()
    assert root['damage_components'] == third['damage_components']
    assert not root['pending_save']


async def test_resistance_ends_before_own_turn_start_hazard(client, db_session, absorb_battle, combat_server_dice):
    session, _, combat, headers, _, actor, _ = absorb_battle
    await cast_from_retaliation(client, db_session, absorb_battle, combat_server_dice)
    await end_turn(client, db_session, absorb_battle)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    before = actor.hp_current
    position = combat.entity_positions[actor.id]
    combat.grid_data = {f'{position["x"]}_{position["y"]}': {
        'terrain': 'hazard', 'damage_type': 'cold', 'damage_dice': '1d6'}}
    await db_session.commit()
    combat_server_dice(damage=[6])
    waiting = await end_turn(client, db_session, absorb_battle)
    await db_session.refresh(actor)
    assert 'cold_resistance' not in actor.conditions
    assert actor.hp_current == before
    prompt = waiting['reaction_prompt']
    assert prompt['trigger'] == 'hazard_absorb'
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json={
        'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline',
    })
    assert response.status_code == 200, response.text
    await db_session.refresh(actor)
    assert actor.hp_current == before - 6
    assert 'cold_resistance' not in actor.conditions
    assert actor.class_resources['absorb_elements']['eligible_turn_token']


@pytest.mark.parametrize('failure', ['before', 'after'])
async def test_rider_expiry_and_turn_receipt_share_transaction(client, db_session, turn_battle, monkeypatch, failure):
    from api.combat import turns
    session, actor, combat, headers, request = turn_battle
    prime_absorb_rider(actor, combat)
    await db_session.commit()
    original = turns.commit_revisioned
    async def failing(db, *args, **kwargs):
        if failure == 'before': await db.flush()
        else: await original(db, *args, **kwargs)
        raise RuntimeError('absorb turn commit interrupted')
    monkeypatch.setattr(turns, 'commit_revisioned', failing)
    url = f'/game/combat/{session.id}/end-turn'
    with pytest.raises(RuntimeError, match='absorb turn commit interrupted'):
        await client.post(url, headers=headers, json=request)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert ('absorb_elements' in actor.class_resources) == (failure == 'before')
    assert combat.current_turn_index == (0 if failure == 'before' else 1)
    monkeypatch.setattr(turns, 'commit_revisioned', original)
    done = await client.post(url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert 'absorb_elements' not in actor.class_resources and combat.current_turn_index == 1
    assert (await client.post(url, headers=headers, json=request)).json() == done.json()


async def test_end_save_choice_keeps_rider_until_turn_actually_ends(client, db_session, turn_battle, combat_server_dice):
    session, actor, combat, headers, request = turn_battle
    actor.char_class, actor.level = 'Fighter', 13
    actor.class_resources = {'indomitable_remaining': 2}
    actor.conditions = ['blinded']
    actor.condition_durations = {'blinded': {'duration': 10, 'save_dc': 18,
        'save_ability': 'wis', 'repeat_save': 'end_of_turn'}}
    prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[2])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/end-turn', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    await db_session.refresh(actor)
    assert actor.class_resources['absorb_elements']['eligible_turn_token'] == turn_token(combat)
    assert (await client.post(url + '/end-turn', headers=headers, json=request)).json() == waiting.json()
    prompt = waiting.json()['reaction_prompt']
    done = await client.post(url + '/reaction', headers=headers, json={
        'reaction_type': 'decline', 'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(actor)
    assert 'absorb_elements' not in actor.class_resources
