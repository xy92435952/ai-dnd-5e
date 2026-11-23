"""A saved hit keeps its original damage policy across a Shield choice."""
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.ray_of_frost_service import sources
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_hazard_absorb_native_156 import dice_plan
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('original_format', ['legacy', 'current'])
async def test_shield_decline_resumes_the_original_frost_damage_policy(
    client, db_session, ai_shield_battle, monkeypatch, original_format,
):
    session, combat, headers, ward, decision = ai_shield_battle
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    ward.spell_slots = {'1st': 2, '3rd': 1}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(level=5, known_spells=['霜能射线'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    decision.return_value['action_name'] = '霜能射线'
    await db_session.commit()
    queues, calls = dice_plan(monkeypatch, d20=[10], damage=[3, 5])
    url = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    first = await client.post(url + '/ai-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    shield = first.json()['reaction_prompt']
    assert {item['type'] for item in shield['options']} == {'shield'}
    await db_session.refresh(combat)
    caster_state = deepcopy(get_turn_state(combat, 'target'))
    frozen = caster_state['ai_spell_continuation']['hit_resolution']
    assert frozen['spell_data']['ray_of_frost_damage_snapshot']['damage_dice'] == '2d8'
    assert len(calls) == 1 and not sources(ward)
    decline = choice(ward, combat, shield, 'decline')

    state = deepcopy(caster_state)
    hit = state['ai_spell_continuation']['hit_resolution']
    hit['spell_data'].pop('ray_of_frost_damage_snapshot')
    if original_format == 'legacy':
        hit.pop('single_attack')
        hit['spell_data']['damage_dice'] = '1d8'
    save_turn_state(combat, 'target', state)
    await db_session.commit()

    if original_format == 'current':
        rejected = await client.post(url + '/reaction', headers=headers, json=decline)
        assert rejected.status_code == 409, rejected.text
        for row in (combat, ward):
            await db_session.refresh(row)
        assert len(calls) == 1 and ward.hp_current == 100 and ward.spell_slots == {'1st': 2, '3rd': 1}
        assert get_turn_state(combat, ward.id)['pending_attack_reaction']['pending_reaction_id'] == shield['pending_reaction_id']
        save_turn_state(combat, 'target', caster_state)
        await db_session.commit()

    second = await client.post(url + '/reaction', headers=headers, json=decline)
    assert second.status_code == 200, second.text
    if original_format == 'current':
        damage = second.json()['reaction_prompt']
        assert damage['resolution_stage'] == 'before_damage'
        assert damage['pending_reaction_id'] != shield['pending_reaction_id']
        assert all(item['type'] == 'absorb_elements' for item in damage['options'])
        parent = await client.post(url + '/ai-turn', headers=headers, json=command)
        assert parent.status_code == 200 and parent.json()['reaction_prompt'] == damage
        absorb = {**choice(ward, combat, damage, 'absorb_elements'), 'spell_slot_level': 3}
        second = await client.post(url + '/reaction', headers=headers, json=absorb)
        assert second.status_code == 200, second.text
        prior = await client.post(url + '/reaction', headers=headers, json=decline)
        assert prior.status_code == 200 and prior.json()['damage'] == 4

    expected = 8 if original_format == 'legacy' else 4
    assert second.json()['damage'] == expected and not second.json()['reaction_prompt']
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - expected
    assert ward.spell_slots == {'1st': 2, '3rd': int(original_format == 'legacy')}
    assert len(sources(ward)) == 1 and sources(ward)[0]['caster_id'] == 'target'
    assert not any(queues.values()) and len(calls) == 3 and decision.await_count == 1
