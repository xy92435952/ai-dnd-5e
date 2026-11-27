"""A genuine exploration trap waits for the defender’s paid counter check."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState
from schemas.gameplay import WorldEntity
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.character_control_service import set_character_control
from services.combat_class_feature_service import resolve_combat_class_feature
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('decision,damage', [('bardic_counterspell_check', 3), ('decline', 6)])
async def test_authored_trap_absorb_keeps_paid_defense_while_world_check_waits(
        client, db_session, sample_session, sample_character, sample_user, recorded_dice, monkeypatch,
        decision, damage):
    session, ward = sample_session, sample_character
    observer = await companion(db_session, session, ward)
    bard = await companion(db_session, session, ward)
    for wizard in (ward, observer):
        wizard.char_class, wizard.level, wizard.hp_current = 'Wizard', 7, 30
        wizard.ability_scores = {**wizard.ability_scores, 'int': 16}
        wizard.derived = {**calc_derived('Wizard', 7, wizard.ability_scores), 'hp_max': 30}
        wizard.equipment, wizard.class_resources, wizard.conditions = {}, {}, []
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    ward.spell_slots = observer.spell_slots = {'3rd': 1}
    bard.char_class = 'Bard'
    bard.derived = calc_derived('Bard', 1, bard.ability_scores)
    bard.class_resources = {'bardic_inspiration_remaining': 1}
    resolve_combat_class_feature(feature='bardic_inspiration', player=bard, player_id=bard.id,
        combat=CombatState(session_id=session.id, turn_states={}), turn_state={'bonus_action_used': False},
        combat_service=None, roll_dice_fn=None,
        target=observer, target_id=observer.id)
    assert get_bardic_inspiration_die(observer) == 'd6'
    set_character_control(session, observer, user_id=sample_user.id)

    enemy_id = 'furnace-counterer'
    npc = {'id': enemy_id, 'name': 'Furnace counterer', 'source_monster_id': 'mage', 'hp_current': 20,
        'char_class': 'Wizard', 'level': 7, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'4th': 1}, 'conditions': [], 'equipment': {}, 'class_resources': {},
        'derived': {'spell_ability': 'int', 'ability_modifiers': {'int': 3}}}
    session.game_state = {**session.game_state, 'companion_ids': [observer.id, bard.id], 'enemies': [npc],
        'location_graph': {'current_location_id': 'furnace-room'}}
    state = read_gameplay_state(session)
    state.world.entities['mage'] = WorldEntity(id='mage', kind='npc', name=npc['name'], location_id='furnace-room')
    write_gameplay_state(session, state)
    scene(session, ward, {ward.id: {'x': 20, 'y': 5}, observer.id: {'x': 5, 'y': 5}, 'mage': {'x': 12, 'y': 5}})
    await db_session.commit()

    trap = {'id': str(uuid4()), 'name': 'Furnace valve', 'save_ability': 'dex', 'save_dc': 15,
        'half_on_save': False, 'damage_dice': '1d6', 'damage_type': 'fire'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The valve discharges a jet of flame.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': ward.id, 'trap': trap}]},
        'player_choices': [{'text': 'Look at the sprung valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose_dice, dice = recorded_dice
    choose_dice(d20=[1, 9], damage=[6, 4])
    header = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/game/sessions/{session.id}'
    root = {'session_id': session.id, 'character_id': ward.id, 'action_text': 'I turn the old valve.',
        'idempotency_key': str(uuid4())}

    async def react(label, payload, status=200):
        return await request(client, f'{decision}-{label}', url+'/exploration-reaction', header, payload, status=status)

    start = await request(client, f'{decision}-world-trap', '/game/action', header, root)
    absorb_prompt = start['exploration_reaction_prompt']
    assert absorb_prompt['type'] == 'absorb_elements' and dice == [(20, 1), (6, 6)]
    absorb = {'prompt_id': absorb_prompt['id'], 'character_id': ward.id,
        'reaction_type': 'absorb_elements', 'spell_slot_level': 3}
    paused = await react('world-paid-absorb', absorb)
    counter_prompt = paused['exploration_reaction_prompt']
    assert counter_prompt['type'] == 'counterspell' and counter_prompt['caster_id'] == enemy_id
    counter = {'prompt_id': counter_prompt['id'], 'character_id': observer.id,
        'reaction_type': 'counterspell', 'spell_slot_level': 3}
    result = await react('world-paid-counter', counter)
    check = result['exploration_reaction_prompt']
    assert check and check['type'] == 'bardic_counterspell_check', result
    assert check['target_id'] == enemy_id and check['reactor_character_id'] == observer.id
    assert check['check_roll']['d20'] == 9 and check['check_roll']['total'] == 12
    assert 'success' not in check['check_roll'] and check['options'][0]['inspiration_die'] == 'd6'
    assert not {'instant_spell_id', '_exploration_trap_absorb_counterspell'}.intersection(check)
    await db_session.refresh(session)
    await db_session.refresh(ward)
    await db_session.refresh(observer)
    window, = windows(session).values()
    assert window.mode == 'exploration' and window.bardic_check.check['result']['d20'] == 9
    assert ward.hp_current == 30 and ward.spell_slots == observer.spell_slots == {'3rd': 0}
    assert get_bardic_inspiration_die(observer) == 'd6' and dice == [(20, 1), (6, 6), (20, 9)]
    assert await react('world-paid-counter-exact', counter) == result
    board = await request(client, f'{decision}-world-check-refresh', url, header)
    assert board['game_state']['pending_exploration_reaction']['id'] == check['id']
    answer = {'prompt_id': check['id'], 'character_id': observer.id, 'reaction_type': decision, 'target_id': enemy_id}
    await react('world-check-wrong-target', {**answer, 'target_id': ward.id}, status=409)
    done = await react('world-check-solution', answer)
    assert not done['exploration_reaction_prompt']
    assert await react('world-check-exact-replay', answer) == done
    assert not (await react('world-initial-absorb-replay', absorb))['exploration_reaction_prompt']
    assert not (await react('world-initial-counter-replay', counter))['exploration_reaction_prompt']
    final = await request(client, f'{decision}-world-parent-replay', '/game/action', header, root)
    assert not final['exploration_reaction_prompt']
    assert final == await request(client, f'{decision}-world-parent-exact', '/game/action', header, root)
    for row in (session, ward, observer):
        await db_session.refresh(row)
    assert ward.hp_current == 30 - damage and ('fire_resistance' in ward.conditions) == (damage == 3)
    assert ward.spell_slots == observer.spell_slots == {'3rd': 0}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert not session.combat_active and not windows(session)
    assert set(budget(session).used) == {ward.id, observer.id, enemy_id}
    assert dice == [(20, 1), (6, 6), (20, 9)] + ([(6, 4)] if damage == 3 else [])
    assert (get_bardic_inspiration_die(observer) is None) == (damage == 3)
    dm.assert_awaited_once()
    capture(f'{decision}-world-final-facts', {'hp': ward.hp_current, 'dice': dice, 'resources': budget(session).used})
