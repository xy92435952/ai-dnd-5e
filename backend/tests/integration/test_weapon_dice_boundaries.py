"""Boundary checks added after full-suite collection; report separately."""
from uuid import uuid4

import pytest

from tests.integration.test_weapon_dice_choice import equip
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case,expected', [('ai', 10), ('no_low', 10), ('one_handed', 4)])
async def test_automatic_and_ineligible_weapon_rolls_never_open_a_manual_choice(client, db_session,
        fighter_battle, combat_server_dice, case, expected):
    from services.character_control_service import set_character_control
    session, actor, combat, headers = fighter_battle
    equip(actor)
    if case == 'ai':
        set_character_control(session, actor, user_id=None)
    if case == 'one_handed':
        actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'grip': 'one_handed'}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3, 4] if case == 'no_low' else [1, 2, 6, 1])
    url = f'/game/combat/{session.id}'
    body = {'combat_id': combat.id, 'entity_id': actor.id, 'request_id': str(uuid4()),
        'expected_turn_token': f'1:0:{actor.id}', 'target_id': 'target', 'action_type': 'melee'}
    rolled = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert rolled.status_code == 200, rolled.text
    result = await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': rolled.json()['pending_attack_id']})
    assert result.status_code == 200 and not result.json().get('pending_damage'), result.text
    assert result.json()['total_damage'] == expected
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 1000 - expected


def test_only_weapon_dice_are_selectable_and_new_low_values_are_final(monkeypatch):
    from fastapi import HTTPException
    from api.combat.schemas import ReactionRequest
    from services.combat_weapon_dice_choice_service import choose_dice
    roll = {'rolls': [1, 2], 'critical_rolls': [1, 6], 'bonus': -4, 'total': 0,
        'maneuver_damage': {'rolls': [1, 2], 'total': 3}, 'smite_damage': {'rolls': [1, 1], 'total': 2}}
    requests = []
    def low(expr):
        requests.append(expr)
        return {'rolls': [1], 'total': 1}
    monkeypatch.setattr('services.combat_weapon_dice_choice_service.roll_dice', low)
    identity = {'character_id': 'hero', 'combat_id': 'battle', 'pending_reaction_id': 'weapon-roll-1'}
    command = ReactionRequest(**identity, reaction_type='gwf_reroll', gwf_dice=[1, 2])
    result = choose_dice(roll, 6, command)
    assert result['rolls'] == [1, 1] and result['critical_rolls'] == [1, 6]
    assert result['total'] == 0 and requests == ['1d6', '1d6']
    assert result['maneuver_damage'] == roll['maneuver_damage'] and result['smite_damage'] == roll['smite_damage']
    assert roll['rolls'] == [1, 2]
    with pytest.raises(HTTPException): choose_dice(result, 6, command)
    with pytest.raises(HTTPException): choose_dice(roll, 6, ReactionRequest(**identity, reaction_type='gwf_reroll', gwf_dice=[4]))
    assert requests == ['1d6', '1d6']


@pytest.mark.parametrize('defense', ['parry', 'absorb_elements'])
async def test_weapon_choice_continues_to_defense_and_replays_the_finished_attack(client, db_session,
        damage_battle, combat_server_dice, defense):
    session, _, combat, headers, ward, actor, _ = damage_battle
    equip(actor)
    if defense == 'absorb_elements':
        from tests.absorb_elements_helpers import prime_absorb_rider
        ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
        ward.known_spells, ward.spell_slots, ward.class_resources = ['Absorb Elements'], {'1st': 2}, {}
        ward.derived = {**ward.derived, 'resistances': []}
        prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[1, 2, 3, 1])
    waiting, damage_request = await roll_damage(client, damage_battle)
    prompt = waiting['reaction_prompt']
    assert [entry['value'] for entry in prompt['dice']] == [1, 2, 3, 1]
    weapon_request = {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': ward.id,
        'reaction_type': 'gwf_reroll', 'gwf_dice': [1, 3]}
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[6, 1, 2, 3])
    selected = await client.post(url + '/reaction', headers=headers, json=weapon_request)
    assert selected.status_code == 200, selected.text
    selected = selected.json()
    assert selected['pending_damage'] and selected['pending_save']
    assert selected['damage_rolls'] == [1, 6] and selected['critical_damage_rolls'] == [3, 1]
    await db_session.refresh(ward)
    assert ward.hp_current == 30
    assert (await client.post(url + '/reaction', headers=headers, json=weapon_request)).json() == selected
    answer = choice(ward, combat, selected['reaction_prompt'], defense)
    combat_server_dice(d20=[1], damage=[4])
    finished = await client.post(url + '/reaction', headers=headers, json=answer)
    assert finished.status_code == 200, finished.text
    if defense == 'parry':
        expected = max(0, selected['raw_damage'] - finished.json()['reaction_effect']['parry']['reduction']) // 2
    else:
        fire = next(part['damage'] for part in selected['damage_components'] if part['damage_type'] == 'fire')
        assert fire == 5
        expected = selected['raw_damage'] - fire + fire // 2
    original = (await client.post(url + '/damage-roll', headers=headers, json=damage_request)).json()
    assert original['total_damage'] == expected and not original['pending_damage']
    replay = await client.post(url + '/reaction', headers=headers, json=weapon_request)
    assert replay.status_code == 200, replay.text
    assert not replay.json()['pending_save'] and not replay.json()['pending_damage']
    assert replay.json()['reaction_prompt'] is None and replay.json()['total_damage'] == expected
    assert replay.json()['weapon_dice_choice'] == selected['weapon_dice_choice']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 - expected
    if defense == 'parry':
        assert ward.class_resources['superiority_dice_remaining'] == 3
    else:
        await db_session.refresh(actor)
        assert ward.spell_slots['1st'] == 1 and 'absorb_elements' not in actor.class_resources
    assert combat.turn_states[actor.id]['attacks_made'] == 1
