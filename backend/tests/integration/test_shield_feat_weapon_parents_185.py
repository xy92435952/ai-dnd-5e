"""The new Shield source also follows existing native weapon-hit parents."""
import pytest

from tests.integration.test_active_hit_confirmation import attack, hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle  # noqa: F401
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_ready_hit_maneuvers import stage
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import choice

pytestmark = pytest.mark.integration


def give_feat(character):
    character.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
        'cantrips': ['Fire Bolt', 'Prestidigitation'], 'spell': 'Shield'}]
    character.class_resources = {**(character.class_resources or {}), 'magic_initiate_spell_uses_remaining': 1}


async def test_feat_shield_in_active_hit_refuses_changed_use_and_preserves_other_slot(
    client, db_session, hit_battle, combat_server_dice,
):
    session, _, combat, headers, defender, attacker, original = hit_battle
    give_feat(defender)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    waiting = await attack(client, hit_battle)
    prompt = waiting['reaction_prompt']
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    assert {row.get('shield_source') for row in prompt['options']} == {None, 'magic_initiate'}
    assert waiting['hit'] and waiting['pending_defense']
    url = f'/game/combat/{session.id}'
    command = {**choice(defender, combat, prompt), 'shield_source': 'magic_initiate'}
    await db_session.refresh(defender)
    defender.class_resources = {**defender.class_resources, 'magic_initiate_spell_uses_remaining': 0}
    await db_session.commit()
    unavailable = await client.post(url+'/reaction', headers=headers, json=command)
    assert unavailable.status_code == 409, unavailable.text
    await db_session.refresh(combat)
    await db_session.refresh(defender)
    assert not combat.turn_states[defender.id].get('reaction_used')
    assert defender.spell_slots == {'1st': 3}
    give_feat(defender)
    await db_session.commit()

    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    resolved = response.json()
    assert resolved['reaction_effect']['hit_blocked']
    assert resolved['reaction_effect']['resource_source'] == 'magic_initiate'
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == resolved
    root = (await client.post(url+'/attack-roll', headers=headers, json=original)).json()
    assert not root['hit'] and root['d20'] == waiting['d20']
    changed = await client.post(url+'/reaction', headers=headers, json={**command, 'shield_source': None})
    assert changed.status_code == 409, changed.text
    await db_session.refresh(combat)
    await db_session.refresh(defender)
    assert defender.spell_slots == {'1st': 3} and defender.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert combat.turn_states[defender.id]['reaction_used'] and combat.turn_states[attacker.id]['attacks_made'] == 1


async def test_feat_shield_in_ready_hit_preserves_move_and_prevents_maneuver_cost(
    client, db_session, incoming_battle, combat_server_dice,
):
    _, defender, combat, _, _ = incoming_battle
    give_feat(defender)
    feat_resources = {'magic_initiate_spell_uses_remaining': 1}
    await db_session.commit()
    _, defender, attacker, combat, headers, url, move, release, prompt = await stage(
        client, db_session, incoming_battle, combat_server_dice, 'trip', roll=14, resources=feat_resources,
    )
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    assert [row['shield_source'] for row in prompt['options']] == ['magic_initiate']
    command = {**ready_choice(defender, combat, prompt, 'shield'), 'shield_source': 'magic_initiate'}
    selected = await client.post(url+'/reaction', headers=headers, json=command)
    assert selected.status_code == 200, selected.text
    result = selected.json()
    assert result['reaction_effect']['hit_blocked']
    assert result['reaction_effect']['resource_source'] == 'magic_initiate'
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result
    for path, request in (('/move', move), ('/reaction', release)):
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    for entity in (defender, attacker, combat):
        await db_session.refresh(entity)
    assert defender.hp_current == 50 and defender.spell_slots == {}
    assert defender.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert attacker.class_resources['superiority_dice_remaining'] == 3
    assert combat.entity_positions[defender.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[defender.id]['movement_used'] == 1
