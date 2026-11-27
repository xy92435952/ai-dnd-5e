"""An actual paid Shield changes attack prediction until its caster's next turn."""
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control

from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import configure_enemy, snapshot
from tests.integration.test_spell_hit_shield import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('target_kind', ['character', 'enemy'])
async def test_prediction_tracks_paid_shield_and_its_turn_boundary(
        client, db_session, hit_battle, combat_turn_intent, recorded_dice, record_property,
        monkeypatch, target_kind):
    session, _, combat, headers, ward, attacker, _ = hit_battle
    target_id = ward.id
    cover_bonus, rolled = 0, 10
    set_character_control(session, ward, user_id=session.user_id)
    ward.derived = {**ward.derived, 'ac': 15}
    if target_kind == 'enemy':
        target_id = await configure_enemy(db_session, hit_battle, 'block')
        attacker.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
        combat.entity_positions = {**combat.entity_positions, target_id: {'x': 9, 'y': 5}}
        combat.grid_data = {**(combat.grid_data or {}), '8_5': 'half_cover'}
        cover_bonus, rolled = 2, 12
    base_ac = 15 + cover_bonus
    shield_ac = base_ac + 5
    turn = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [turn[target_id],
        *(row for identity, row in turn.items() if identity not in {target_id, attacker.id}),
        turn[attacker.id]]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()
    configure_dice, dice = recorded_dice
    configure_dice(d20=[rolled] * 3)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
    url = f'/game/combat/{session.id}'

    async def post(path, payload):
        response = await client.post(url + path, headers=headers, json=payload)
        assert response.status_code == 200, (path, response.status_code, response.json())
        return response.json()

    async def predict():
        state = await snapshot(db_session, session, combat, ward, attacker)
        rolled = list(dice)
        body = {'attacker_id': attacker.id, 'target_id': target_id, 'action_key': 'atk'}
        result = await post('/predict', body)
        assert await post('/predict', body) == result
        assert dice == rolled
        assert await snapshot(db_session, session, combat, ward, attacker) == state
        return result

    async def attack_command():
        return await combat_turn_intent(session.id, {'entity_id': attacker.id, 'target_id': target_id})

    before = await predict()
    body = await attack_command()
    original = await post('/attack-roll', body)
    if target_kind == 'character':
        assert original['hit'] and original['target_ac'] == base_ac
        await post('/reaction', choice(ward, combat, original['reaction_prompt']))
        original = await post('/attack-roll', body)
    assert not original['hit'] and original['target_ac'] == shield_ac

    shielded = await predict()
    next_attack = await post('/attack-roll', await attack_command())
    record_property('shielded_preview_ac', shielded['effective_target_ac'])
    record_property('shielded_actual_ac', next_attack['target_ac'])
    assert next_attack['attack_total'] == original['attack_total']
    assert (next_attack['hit'], next_attack['target_ac']) == (False, shield_ac)
    assert dice == [(20, rolled)] * 2

    advance = await post('/end-turn', await combat_turn_intent(session.id))
    assert advance['next_turn_index'] == 0
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    await db_session.refresh(session)
    defender = ward if target_kind == 'character' else next(
        row for row in session.game_state['enemies'] if row['id'] == target_id)
    conditions = defender.conditions if target_kind == 'character' else defender['conditions']
    slots = defender.spell_slots if target_kind == 'character' else defender['spell_slots']
    assert 'shield_spell' not in conditions
    assert slots['1st'] == (2 if target_kind == 'character' else 0)
    assert not combat.turn_states[target_id].get('reaction_used')
    expired = await predict()
    record_property('effective_ac', [row['effective_target_ac'] for row in (before, shielded, expired)])
    record_property('hit_rate', [row['hit_rate'] for row in (before, shielded, expired)])
    assert before['cover_bonus'] == shielded['cover_bonus'] == expired['cover_bonus'] == cover_bonus

    for entry in combat.turn_order[:-1]:
        intent = await combat_turn_intent(session.id)
        if entry.get('is_enemy'):
            await post('/ai-turn', {key: intent[key] for key in ('combat_id', 'expected_turn_token')})
        else:
            await post('/end-turn', intent)
    exposed_body = await attack_command()
    exposed_attack = await post('/attack-roll', exposed_body)
    if target_kind == 'character':
        await post('/reaction', choice(ward, combat, exposed_attack['reaction_prompt'], 'decline'))
        exposed_attack = await post('/attack-roll', exposed_body)
    assert exposed_attack['attack_total'] == original['attack_total']
    assert (exposed_attack['hit'], exposed_attack['target_ac']) == (True, base_ac)
    assert dice == [(20, rolled)] * 3

    assert before['target_ac'] == shielded['target_ac'] == expired['target_ac'] == 15
    assert before['effective_target_ac'] == expired['effective_target_ac'] == base_ac
    assert shielded['effective_target_ac'] == next_attack['target_ac']
    assert shielded['hit_rate'] == pytest.approx(before['hit_rate'] - 0.25)
    assert shielded['expected_damage'] < before['expected_damage']
    assert expired['hit_rate'] == before['hit_rate']
    assert expired['expected_damage'] == before['expected_damage']
