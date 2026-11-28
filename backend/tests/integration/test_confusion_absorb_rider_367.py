"""Absorb Elements charges the next compulsory Confusion melee hit exactly once."""
from unittest.mock import AsyncMock

import pytest

from services.combat_absorb_elements_service import apply_absorb_elements_state, eligible_absorb_rider
from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['mixed', 'same-type', 'critical', 'shield', 'miss', 'mixed-response-loss'])
async def test_confused_npc_first_melee_hit(client, db_session, fighter_battle, combat_turn_intent,
        recorded_dice, monkeypatch, mode):
    lost_response = mode == 'mixed-response-loss'
    if lost_response:
        mode = 'mixed'
    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 50}
    ward.hp_current = 50
    ward.conditions = ['cold_resistance'] if mode == 'same-type' else []
    ward.concentration, ward.class_resources = 'Bless', {}
    spells = {'mixed': ['Absorb Elements'], 'shield': ['Shield']}.get(mode, [])
    ward.known_spells = ward.prepared_spells = spells
    ward.spell_slots = {'1st': int(bool(spells))}
    actor = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Claw', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
         'damage_type': {'mixed': 'fire', 'same-type': 'cold'}.get(mode, 'slashing'), 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    apply_absorb_elements_state(actor, 'cold', 3, combat=combat)
    cast_id = actor['class_resources']['absorb_elements']['cast_id']
    assert eligible_absorb_rider(actor, combat) is None
    session.game_state = {**session.game_state, 'enemies': [actor]}
    await db_session.commit()
    queue, rolls = recorded_dice
    d20 = {'critical': 20, 'miss': 1}.get(mode, 12)
    queue(d20=[d20, 20], damage=[5, 4, 3, 3, 3, 4, 4, 4] if mode == 'critical' else [5, 3, 3, 3])
    url = f'/game/combat/{session.id}'

    async def post(path, body):
        response = await client.post(url + path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    body = await combat_turn_intent(session.id)
    opened = await post('/end-turn', body)
    pending = opened.get('reaction_prompt')
    choices = None
    if mode in {'mixed', 'shield'}:
        assert pending, opened
        await db_session.refresh(session)
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        live, = session.game_state['enemies']
        assert eligible_absorb_rider(live, combat)['cast_id'] == cast_id and ward.hp_current == 50
        assert 'cold_resistance' not in live['conditions']
        assert await post('/end-turn', body) == opened
        snapshot = await client.get(url, headers=headers)
        assert snapshot.status_code == 200
        assert cast_id not in snapshot.text
        restored = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
        assert restored['pending_reaction_id'] == pending['pending_reaction_id']
        choices = {'character_id': ward.id, 'combat_id': combat.id, 'target_id': actor['id'],
            'pending_reaction_id': pending['pending_reaction_id']}
        if mode == 'mixed':
            assert {(opt['type'], opt.get('absorb_elements_damage_type')) for opt in restored['options']} == {
                ('absorb_elements', 'fire'), ('absorb_elements', 'cold')}
            assert rolls == [(20, 12), (6, 5), (6, 3), (6, 3), (6, 3)]
            choices.update(reaction_type='absorb_elements', spell_slot_level=1, absorb_elements_damage_type='cold')
        else:
            assert rolls == [(20, 12)]
            choices.update(reaction_type='shield', spell_slot_level=1)
        if lost_response:
            from services import combat_confusion_shield_service

            commit = combat_confusion_shield_service.commit_revisioned

            async def interrupt(db, game, **kwargs):
                await commit(db, game, **kwargs)
                raise RuntimeError('committed confusion response interrupted')

            with monkeypatch.context() as scoped:
                scoped.setattr(combat_confusion_shield_service, 'commit_revisioned', interrupt)
                with pytest.raises(RuntimeError, match='committed confusion response interrupted'):
                    await post('/reaction', choices)
            await db_session.refresh(session)
            await db_session.refresh(ward)
            assert ward.hp_current == 41 and ward.spell_slots == {'1st': 0}
            assert 'absorb_elements' not in session.game_state['enemies'][0]['class_resources']
        resolved = await post('/reaction', choices)
        assert await post('/reaction', choices) == resolved
    terminal = await post('/end-turn', body)
    assert await post('/end-turn', body) == terminal
    attack = terminal['confusion_turn']['attack']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    live, = session.game_state['enemies']
    assert 'cold_resistance' not in live['conditions']
    damage = {'mixed': 9, 'same-type': 7, 'critical': 30, 'shield': 0, 'miss': 0}[mode]
    assert (attack['damage'], ward.hp_current) == (damage, 50 - damage)
    if not damage:
        assert not attack['hit'] and attack['damage_roll'] is None
        assert eligible_absorb_rider(live, combat)['cast_id'] == cast_id and rolls == [(20, d20)]
        return

    assert eligible_absorb_rider(live, combat) is None and 'absorb_elements' not in live['class_resources']
    dice = attack['damage_roll']['hit_rider_rolls']
    assert [row['total'] for row in dice] == ([9, 12] if mode == 'critical' else [9])
    assert all(row['damage_type'] == 'cold' and row['source'] == 'absorb_elements' for row in dice)
    assert cast_id not in str(attack)
    assert attack['concentration_check']['dc'] == (15 if mode == 'critical' else 10)
    damage_rolls = [5, 4, 3, 3, 3, 4, 4, 4] if mode == 'critical' else [5, 3, 3, 3]
    assert rolls == [(20, d20), *((6, value) for value in damage_rolls), (20, 20)]
    recorded = [row.dice_result['confusion_attack'] for row in await logs(db_session, session)
        if (row.dice_result or {}).get('confusion_attack')]
    assert [row['damage'] for row in recorded] == [damage]


async def test_confused_character_next_turn_arms_and_consumes_rider(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, monkeypatch):
    session, actor, combat, headers = fighter_battle
    actor.conditions, actor.condition_durations = ['confused'], confusion(8, target_id='target')
    actor.equipment = {'weapons': [{'name': 'Plain blade', 'equipped': True, 'damage': '1d8',
        'damage_type': 'slashing', 'magical': False, 'type': 'melee'}]}
    actor.derived = {**actor.derived, 'ability_modifiers': {**actor.derived['ability_modifiers'], 'str': 0}}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    original, = session.game_state['enemies']
    enemy = dict(original)
    enemy['hp_current'] = 40
    enemy['derived'] = {**enemy['derived'], 'hp_max': 40}
    enemy['char_class'], enemy['level'] = 'Wizard', 3
    enemy['known_spells'] = enemy['prepared_spells'] = ['Absorb Elements']
    enemy['spell_slots'], enemy['class_resources'] = {'1st': 1}, {}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    assert eligible_absorb_rider(actor, combat) is None
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[5, 5])
    url = f'/game/combat/{session.id}'
    body = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opened = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert opened.status_code == 200, opened.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    saved, = session.game_state['enemies']
    assert (saved['hp_current'], saved['spell_slots']) == (33, {'1st': 0})
    assert 'fire_resistance' in saved['conditions'] and 'fire_resistance' not in actor.conditions
    assert 'absorb_elements' not in actor.class_resources
    assert rolls == [(20, 12), (8, 5), (6, 5)]
    stale = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert stale.status_code == 409 and 'AI turn token is stale' in stale.json()['detail']
    assert rolls == [(20, 12), (8, 5), (6, 5)]
