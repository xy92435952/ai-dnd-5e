"""A trusted exploration trap can pause for a Lore Bard before the counter result."""

import json
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from api.auth import create_token
from schemas.gameplay import WorldEntity
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['cutting_words_counterspell_check', 'decline', 'deafened'])
async def test_paid_npc_counter_check_can_be_cut_before_authored_trap_harm(
        client, db_session, sample_session, sample_character, sample_user, recorded_dice, monkeypatch, mode):
    session, ward = sample_session, sample_character
    ward.char_class, ward.level, ward.hp_current = 'Wizard', 7, 30
    ward.derived = {**calc_derived('Wizard', 7, ward.ability_scores), 'hp_max': 30}
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots, ward.equipment, ward.class_resources, ward.conditions = {'4th': 1}, {}, {}, []

    observer = await companion(db_session, session, ward)
    observer.name, observer.char_class, observer.subclass, observer.level = 'Lore observer', 'Bard', 'Lore', 4
    observer.derived = calc_derived('Bard', 4, observer.ability_scores, 'Lore')
    observer.hp_current, observer.conditions, observer.equipment = 12, [], {}
    observer.known_spells = observer.prepared_spells = []
    observer.class_resources = {'bardic_inspiration_remaining': 2}
    set_character_control(session, observer, user_id=sample_user.id)

    enemy_id = 'valve-counterer'
    enemy = {'id': enemy_id, 'name': 'Valve counterer', 'source_monster_id': 'mage', 'hp_current': 20,
        'char_class': 'Wizard', 'level': 7, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}, 'conditions': [], 'equipment': {}, 'class_resources': {},
        'derived': {'spell_ability': 'int', 'ability_modifiers': {'int': 3}}}
    session.game_state = {**session.game_state, 'companion_ids': [observer.id], 'enemies': [enemy],
        'location_graph': {'current_location_id': 'valve-room'}}
    state = read_gameplay_state(session)
    state.world.entities['mage'] = WorldEntity(id='mage', kind='npc', name=enemy['name'], location_id='valve-room')
    write_gameplay_state(session, state)
    scene(session, ward, {ward.id: {'x': 20, 'y': 5}, observer.id: {'x': 5, 'y': 5}, 'mage': {'x': 12, 'y': 5}})
    await db_session.commit()

    trap = {'id': str(uuid4()), 'name': 'Furnace valve', 'save_ability': 'dex', 'save_dc': 15,
        'half_on_save': False, 'damage_dice': '1d6', 'damage_type': 'fire'}
    narration = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The valve discharges a jet of flame.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{'target_id': ward.id, 'trap': trap}]},
        'player_choices': [{'text': 'Look at the sprung valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', narration)
    queue_dice, rolls = recorded_dice
    queue_dice(d20=[1, 11], damage=[6, 4])
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    original = {'session_id': session.id, 'character_id': ward.id, 'action_text': 'I turn the old valve.',
        'idempotency_key': str(uuid4())}

    async def react(label, payload, status=200):
        return await request(client, f'{mode}-{label}', url, headers, payload, status=status)

    start = await request(client, f'{mode}-world-trap', '/game/action', headers, original)
    attack = start['exploration_reaction_prompt']
    assert attack['type'] == 'absorb_elements' and rolls == [(20, 1), (6, 6)]
    payment = {'prompt_id': attack['id'], 'character_id': ward.id, 'reaction_type': 'absorb_elements',
        'spell_slot_level': 4}
    waiting = await react('paid-absorb', payment)
    check = waiting['exploration_reaction_prompt']
    assert check and check['type'] == 'cutting_words_counterspell_check', waiting
    assert check['target_id'] == enemy_id and check['reactor_character_id'] == observer.id
    assert check['check_roll']['d20'] == 11 and check['check_roll']['total'] == 14
    assert 'success' not in check['check_roll'] and check['options'][0]['inspiration_die'] == 'd6'
    assert not {'cutting_words_check', 'instant_spell_id', '_exploration_trap_absorb_counterspell'}.intersection(check)
    for instance in (session, ward, observer):
        await db_session.refresh(instance)
    active, = windows(session).values()
    assert active.mode == 'exploration' and active.stack[-1].caster_id == enemy_id
    assert ward.hp_current == 30 and ward.spell_slots == {'4th': 0}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert observer.class_resources['bardic_inspiration_remaining'] == 2
    assert rolls == [(20, 1), (6, 6), (20, 11)]
    retry = await react('paid-absorb-replay', payment)
    assert retry['exploration_reaction_prompt'] == check

    use = mode == 'cutting_words_counterspell_check'
    answer = {'prompt_id': check['id'], 'character_id': observer.id, 'target_id': enemy_id,
        'reaction_type': mode if use else 'decline'}
    await react('wrong-target', {**answer, 'target_id': ward.id}, status=409)
    if mode == 'deafened':
        session.game_state = {**session.game_state, 'enemies': [
            {**session.game_state['enemies'][0], 'conditions': ['deafened']}]}
        await db_session.commit()
        session_url = f'/game/sessions/{session.id}'
        board = await request(client, 'deafened-stale-board', session_url, headers)
        paid = await react('deafened-stale-paid', payment)
        original_replay = await request(client, 'deafened-stale-action', '/game/action', headers, original)
        for stale in (board['game_state']['pending_exploration_reaction'], paid['exploration_reaction_prompt'],
                      original_replay['exploration_reaction_prompt']):
            assert stale['id'] == check['id'] and stale['can_decline']
            assert not stale['options'] and not stale['available_reactions']
        await react('cannot-hear-now', {**answer, 'reaction_type': 'cutting_words_counterspell_check'}, status=409)
        assert rolls == [(20, 1), (6, 6), (20, 11)]
    terminal = await react('settled', answer)
    assert not terminal['exploration_reaction_prompt']
    assert await react('settled-replay', answer) == terminal
    assert not (await react('absorb-terminal-replay', payment))['exploration_reaction_prompt']
    parent = await request(client, f'{mode}-parent-finished', '/game/action', headers, original)
    assert not parent['exploration_reaction_prompt']
    assert await request(client, f'{mode}-parent-replay', '/game/action', headers, original) == parent
    for instance in (session, ward, observer):
        await db_session.refresh(instance)
    assert ward.hp_current == (27 if use else 24)
    assert ('fire_resistance' in ward.conditions) is use
    assert ward.spell_slots == {'4th': 0} and session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert observer.class_resources['bardic_inspiration_remaining'] == (1 if use else 2)
    assert set(budget(session).used) == {ward.id, enemy_id} | ({observer.id} if use else set())
    assert rolls == [(20, 1), (6, 6), (20, 11)] + ([(6, 4)] if use else [])
    assert not session.combat_active and not windows(session)
    narration.assert_awaited_once()
    capture(f'{mode}-world-facts', {'hp': ward.hp_current, 'rolls': rolls, 'reaction_used': budget(session).used})
