"""A legend's end-of-turn attack precedes the next character's Shield expiry."""
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import record_turn_start, turn_token
from services.combat_banishment_service import LEDGER_KEY as BANISHMENT_LEDGER, begin_banishment
from services.combat_ready_action_service import build_ready_attack_payload
from services.combat_turn_start_effect_service import LEDGER_KEY
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice as hazard_choice
from tests.integration.test_spell_hit_shield import choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['blocked', 'critical', 'skip', 'hazard', 'banishment', 'legacy', 'ai', 'tombstone'])
async def test_existing_shield_blocks_a_legendary_attack_at_the_previous_turn_end(
        client, db_session, shield_battle, combat_turn_intent, boss_window_intent, recorded_dice, monkeypatch, mode):
    session, caster, combat, host, _, ward = shield_battle
    ward.prepared_spells = ['Shield']
    original_enemy, = session.game_state['enemies']
    enemy = {**original_enemy, 'legendary_action_uses': 3, 'legendary_action_uses_remaining': 3,
        'legendary_actions': [{'id': 'tail', 'name': 'Tail', 'type': 'attack',
            'target_ids': [ward.id], 'attack_bonus': 5, 'damage_dice': '1d8', 'damage_type': 'slashing', 'range': 5, 'cost': 1}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 7, 'y': 5}}
    if mode in {'banishment', 'ai'}:
        minion = {'id': 'minion', 'name': 'Minion', 'hp_current': 20, 'derived': {'ac': 12, 'hp_max': 20}}
        session.game_state = {**session.game_state, 'enemies': [enemy, minion]}
        minion_turn = {'character_id': minion['id'], 'is_enemy': True}
        if mode == 'ai':
            combat.turn_order = [combat.turn_order[0], minion_turn, *combat.turn_order[1:]]
        else:
            combat.turn_order = [*combat.turn_order, minion_turn]
        combat.entity_positions = {**combat.entity_positions, minion['id']: {'x': 8, 'y': 5}}
    if mode == 'banishment':
        ward.concentration = 'Banishment'
        await db_session.flush()
        combat.current_turn_index = 1
        await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
            target_ids=[minion['id']], spell_level=4, cast_id='previous-banishment')
        combat.current_turn_index, combat.round_number = 0, 11
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[10, 20 if mode == 'critical' else 12, 1], damage=[4, 3])
    url = f'/game/combat/{session.id}'

    async def post(route, payload):
        response = await client.post(url + route, headers=host, json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    cast = await combat_turn_intent(session.id, {
        'caster_id': caster.id, 'target_ids': [ward.id], 'spell_name': 'Fire Bolt', 'spell_level': 0})
    planned = await post('/spell-roll', cast)
    waiting = await post('/spell-confirm', {'pending_spell_id': planned['pending_spell_id']})
    assert waiting['pending_defense']
    board = (await client.get(url, headers=host)).json()
    prompt = board['turn_states'][ward.id]['pending_attack_reaction']
    paid = await post('/reaction', choice(ward, combat, prompt))
    assert paid['reaction_effect']['hit_blocked']
    await db_session.refresh(ward)
    assert 'shield_spell' in ward.conditions and ward.spell_slots == {'1st': 2}
    assert rolls == [(20, 10)]

    if mode == 'hazard':
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=caster.user_id)
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
        await db_session.refresh(combat)
        combat.grid_data = {**(combat.grid_data or {}), '6_5': {'type': 'hazard', 'damage_dice': '1d6',
            'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
        await db_session.commit()
    if mode == 'banishment':
        await db_session.refresh(combat)
        saved = get_turn_state(combat, ward.id)
        saved['ready_action'] = build_ready_attack_payload(actor_id=ward.id, actor_name=ward.name,
            target_id='minion', target_name='Minion')
        save_turn_state(combat, ward.id, saved)
        await db_session.commit()
    end_intent = await combat_turn_intent(session.id)
    end = await post('/end-turn', end_intent)
    legendary = end['legendary_action_prompt']
    assert legendary['trigger_entity_id'] == caster.id
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert combat.current_turn_index == end['next_turn_index'] == 0
    assert 'shield_spell' in ward.conditions and get_turn_state(combat, ward.id)['reaction_used']
    waiting_board = (await client.get(url, headers=host)).json()
    assert waiting_board['legendary_action_prompt']['window_id'] == legendary['window_id']
    assert 'next_turn_after_legendary' not in str(waiting_board)
    assert await post('/end-turn', end_intent) == end
    if mode == 'banishment':
        assert 'minion' not in combat.entity_positions and ward.concentration == 'Banishment'
        assert get_turn_state(combat, ward.id)['ready_action']
    assert rolls == [(20, 10)]
    if mode == 'tombstone':
        from services.gameplay_domain import read_gameplay_state, write_gameplay_state
        await db_session.refresh(session)
        game = read_gameplay_state(session)
        turn_key = f"turn-command:{end_intent['combat_id']}:{end_intent['request_id']}"
        game.adjudication.combat_commands[turn_key].response = None
        write_gameplay_state(session, game)
        await db_session.commit()
    if mode == 'ai':
        first_skip = {key: legendary[key] for key in ('combat_id', 'window_id')}
        await post('/legendary-action/skip', first_skip)
        decision = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
        monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
        await db_session.refresh(combat)
        assert combat.current_turn_index == 1
        ai_intent = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        ai = await post('/ai-turn', ai_intent)
        assert ai['next_turn_index'] == 1 and ai['legendary_action_prompt']['trigger_entity_id'] == minion['id']
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert combat.current_turn_index == 1 and 'shield_spell' in ward.conditions
        assert get_turn_state(combat, ward.id)['reaction_used']
    if mode == 'legacy':
        # A saved pre-fix window already stood on the next actor's turn.
        from api.combat._shared import _set_active_ai_control_prompt
        await db_session.refresh(session)
        combat.grid_data = {key: value for key, value in (combat.grid_data or {}).items() if key != LEDGER_KEY}
        combat.current_turn_index = 1
        save_turn_state(combat, ward.id, {**get_turn_state(combat, ward.id), 'reaction_used': False})
        record_turn_start(combat, ward, db=db_session, session_id=session.id)
        _set_active_ai_control_prompt(session, combat=combat, legendary_action_prompt=legendary)
        ward.spell_slots = {'1st': 0}
        await db_session.commit()
    if mode == 'skip':
        route = '/legendary-action/skip'
        boss = {key: legendary[key] for key in ('combat_id', 'window_id')}
    else:
        route = '/legendary-action'
        boss = await boss_window_intent(session.id, 'legendary',
            {'actor_id': enemy['id'], 'action_id': 'tail', 'target_id': ward.id})
    tail = await post(route, boss)
    next_index = 2 if mode == 'ai' else 1
    if mode != 'legacy':
        assert tail['next_turn_index'] == next_index
    if mode != 'skip':
        expected = (17, 15, True) if mode == 'legacy' else (25, 20, True) if mode == 'critical' else (17, 20, False)
        assert (tail['attack']['attack_total'], tail['attack']['target_ac'], tail['attack']['hit']) == expected
        assert bool(tail['attack']['is_crit']) is (mode == 'critical')
    outcome_dice = [(20, 10)]
    if mode != 'skip':
        outcome_dice.append((20, 20 if mode == 'critical' else 12))
    if mode == 'critical':
        outcome_dice += [(8, 4), (8, 3)]
    elif mode == 'legacy':
        outcome_dice += [(8, 4)]
    if mode == 'hazard':
        prompt = tail['reaction_prompt']
        assert tail['pending_save'] and prompt['reactor_character_id'] == ward.id, (prompt, tail['turn_start_hazard'], rolls)
        assert not tail.get('legendary_action_prompt')
        assert (await post('/end-turn', end_intent))['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
        assert await post(route, boss) == tail
        choice_request = hazard_choice(ward, combat, prompt, 'decline')
        settled = await post('/reaction', choice_request)
        assert settled['turn_start_hazard']['hp_after'] == 96 and not settled['pending_save']
        assert await post('/reaction', choice_request) == settled
        tail = await post(route, boss)
        assert tail['turn_start_hazard']['hp_after'] == 96 and not tail['reaction_prompt']
        outcome_dice += [(6, 4), (20, 1)]

    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == (93 if mode == 'critical' else 96 if mode in {'legacy', 'hazard'} else 100)
    assert ward.spell_slots == {'1st': 0 if mode == 'legacy' else 2}
    assert 'shield_spell' not in ward.conditions and 'shield_spell' not in ward.condition_durations
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    assert combat.current_turn_index == next_index
    assert get_turn_state(combat, ward.id)['turn_start_token'] == turn_token(combat)
    if mode == 'banishment':
        assert combat.entity_positions['minion'] == {'x': 8, 'y': 5} and ward.concentration is None
        assert not get_turn_state(combat, ward.id).get('ready_action')
        arrived = combat.grid_data[BANISHMENT_LEDGER]['casts']['previous-banishment']['targets']['minion']
        assert arrived['status'] == 'returned' and not arrived['return_event']['ready_candidates']
        assert not tail['reaction_prompt']
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == (3 if mode == 'skip' else 2)
    if mode == 'tombstone':
        queued = await client.post(url + '/end-turn', headers=host, json=end_intent)
        assert queued.status_code == 409
    elif mode != 'legacy':
        replayed_end = await post('/end-turn', end_intent)
        assert replayed_end['next_turn_index'] == 1 and not replayed_end['legendary_action_prompt']
        assert replayed_end == await post('/end-turn', end_intent)
    assert await post(route, boss) == tail
    if mode == 'ai':
        await_response = await client.post(url + '/ai-turn', headers=host, json=ai_intent)
        assert await_response.status_code == 409
        decision.assert_awaited_once()
    assert rolls == outcome_dice
