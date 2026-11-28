"""Verify an allied AI weapon turn through an opponent's paid elemental defense."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import instant_counterspell_service
from services.ai_combat_agent import get_ai_decision as real_ai_decision
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_protection import active_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import (  # noqa: F401
    incoming_battle, protection_battle, recorded_dice, request, snapshot,
)
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice

pytestmark = pytest.mark.integration


def assert_first_hit_receipt(summary, *, resisted):
    effect, = summary['enemy_weapon_absorptions']
    assert effect['attack_index'] == 0 and effect['damage_roll']['rolls'] == [6]
    typed, = effect['damage_resolution_components']
    assert typed['damage_type'] == 'fire' and typed['damage_before_resistance'] == 9
    assert typed['damage_after_resistance'] == (4 if resisted else 9)
    return effect


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'guest-declines', 'guest-counters', 'enemy-counter-counters', 'child-receipt-fault',
])
async def test_allied_weapon_absorb_keeps_the_original_multihit(client, db_session, active_battle,
        recorded_dice, monkeypatch, mode):
    session, host_character, combat, host, ward, ally, _ = active_battle
    ally.user_id = host_character.user_id
    observer, guest = await add_counter_guest(db_session, session, combat, ally, position=6)
    if mode == 'automatic':
        observer.spell_slots = {'3rd': 0}
    set_character_control(session, host_character, user_id=session.user_id)
    set_character_control(session, ward, user_id=session.user_id)
    ally.fighting_style = 'Defense'
    ally.ability_scores = {**ally.ability_scores, 'str': 16}
    ally.derived = {**calc_derived('Fighter', 5, ally.ability_scores), 'hp_max': 30}
    ally.equipment = {'weapons': [{'name': 'Ember blade', 'damage': '1d8', 'damage_type': 'fire',
        'type': 'melee', 'equipped': True, 'magical': True}]}
    absorber, = deepcopy(session.game_state['enemies'])
    enemy_id, rival_id = absorber['id'], 'enemy-counter-ally'
    eligible, nested = mode != 'empty-slot', mode == 'enemy-counter-counters'
    absorber.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': int(eligible)},
        conditions=[], equipment={}, class_resources={})
    absorber['derived'] = {**absorber['derived'], 'ac': 14, 'resistances': [], 'damage_resistances': []}
    enemies = [absorber]
    combat.entity_positions = {ally.id: {'x': 5, 'y': 5}, enemy_id: {'x': 6, 'y': 5},
        observer.id: {'x': 6, 'y': 6}, host_character.id: {'x': 4, 'y': 5}, ward.id: {'x': 4, 'y': 6}}
    combat.turn_order = [{'character_id': row.id, 'name': row.name, 'is_player': row.is_player}
        for row in (ally, host_character, observer, ward)]
    combat.turn_order = [*combat.turn_order,
        {'character_id': enemy_id, 'name': absorber['name'], 'is_enemy': True}]
    if nested:
        enemies.append({'id': rival_id, 'name': 'Enemy counter-caster', 'hp_current': 100,
            'char_class': 'Wizard', 'level': 5, 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 14, 'hp_max': 100, 'spell_ability': 'int'}, 'equipment': {},
            'class_resources': {}, 'conditions': []})
        combat.entity_positions = {**combat.entity_positions, rival_id: {'x': 7, 'y': 5}}
        combat.turn_order = [*combat.turn_order,
            {'character_id': rival_id, 'name': 'Enemy counter-caster', 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.current_turn_index, combat.turn_states = 0, {}
    await db_session.commit()

    controller = await request(client, 'delegate-active-weapon-attacker',
        f'/game/sessions/{session.id}/characters/{ally.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, ally) and not is_ai_controlled(session, observer)

    async def choose(messages):
        line = next(item for item in messages[-1].content.splitlines() if item.startswith('本轮候选行动'))
        selected = next(item for item in json.loads(line.partition('：')[2])
            if item['action_type'] == 'attack' and item['target_id'] == enemy_id)
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', real_ai_decision)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=[None]))
    dice, rolls = recorded_dice
    dice(d20=[12, 14], damage=[6, 5])
    first = [(20, 12), (8, 6)]
    both = [*first, (20, 14), (8, 5)]
    url = f'/game/combat/{session.id}'
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'allied-active-original-turn', url + '/ai-turn', host, ai)
    paid = await snapshot(db_session, session, combat, ally, observer)
    raw = session.game_state['enemies'][0]
    assert planner.await_count == 1, opening
    if not eligible:
        assert not opening.get('pending_counterspell') and opening['damage'] == 17
        assert raw['hp_current'] == 83 and raw['spell_slots'] == {'1st': 0}
        assert not get_turn_state(combat, enemy_id).get('reaction_used')
        assert get_turn_state(combat, ally.id)['attacks_made'] == 2 and rolls == both
        assert combat.current_turn_index == 1
        return

    if mode == 'automatic':
        assert raw['hp_current'] == 92 and raw['spell_slots'] == {'1st': 0}, (
            'Eligible enemy never automatically absorbed fire with no reactor', raw['hp_current'], raw['spell_slots'], rolls)
        assert opening['damage'] == 8 and opening['attack_result']['d20'] == 12
        assert_first_hit_receipt(opening, resisted=True)
        assert not opening.get('pending_counterspell') and not read_gameplay_state(session).adjudication.instant_counter_windows
        assert get_turn_state(combat, enemy_id)['reaction_used'] and 'fire_resistance' in raw['conditions']
        assert not get_turn_state(combat, observer.id).get('reaction_used')
        assert await request(client, 'allied-active-automatic-exact-replay', url + '/ai-turn', host, ai) == opening
        assert await snapshot(db_session, session, combat, ally, observer) == paid
        assert get_turn_state(combat, ally.id)['attacks_made'] == 2
        assert combat.current_turn_index == 1 and rolls == both and planner.await_count == 1
        return

    assert raw['hp_current'] == 100 and raw['spell_slots'] == {'1st': 0} and rolls == first, (
        'Eligible enemy never opened the first weapon hit Counterspell window', mode,
        raw['hp_current'], raw['spell_slots'], rolls, planner.await_count)
    assert opening['pending_counterspell'] and opening.get('reaction_prompt') is None
    assert opening['attack_result']['d20'] == 12 and combat.current_turn_index == 0
    assert get_turn_state(combat, enemy_id)['reaction_used'] and observer.spell_slots == {'3rd': 1}
    assert 'fire_resistance' not in raw['conditions']
    guest_board = await request(client, 'allied-weapon-guest-board', url, guest)
    prompt = guest_board['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == enemy_id and prompt['spell_level'] == 1
    host_board = await request(client, 'allied-weapon-host-board', url, host)
    assert prompt['pending_reaction_id'] not in json.dumps([opening, host_board])
    assert await request(client, 'allied-active-while-waiting', url + '/ai-turn', host, ai) == opening
    decline = mode == 'guest-declines'
    reply = choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
        **({} if decline else {'spell_slot_level': 3}))
    await request(client, 'allied-weapon-reject-host', url + '/reaction', host, reply, status=403)
    await request(client, 'allied-weapon-reject-target', url + '/reaction', guest,
        {**reply, 'target_id': ally.id}, status=409)
    assert await snapshot(db_session, session, combat, ally, observer) == paid and rolls == first

    if mode == 'child-receipt-fault':
        remember_choices = instant_counterspell_service.remember_choices

        async def fail_after_child_receipt(*args, **kwargs):
            await remember_choices(*args, **kwargs)
            raise RuntimeError('allied weapon absorb child receipt fault')

        with monkeypatch.context() as patch:
            patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child_receipt)
            with pytest.raises(RuntimeError, match='allied weapon absorb child receipt fault'):
                await client.post(url + '/reaction', headers=guest, json=reply)
        assert await snapshot(db_session, session, combat, ally, observer) == paid
        assert rolls == first and planner.await_count == 1
        assert await request(client, 'allied-active-after-rolled-back-reply', url + '/ai-turn', host, ai) == opening
    original_damage = not (decline or nested)
    answered = await request(client, 'allied-active-defender-reply', url + '/reaction', guest, reply)
    first_hp = 91 if original_damage else 96
    assert answered['target_new_hp'] == first_hp and answered['ai_turn_resumable']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == first_hp and rolls == first
    terminal = await request(client, 'allied-active-terminal-turn', url + '/ai-turn', host, ai)
    end = await snapshot(db_session, session, combat, ally, observer)
    expected_damage = 17 if original_damage else 8
    assert terminal['damage'] == expected_damage and terminal['attack_result']['d20'] == 12
    effect = assert_first_hit_receipt(terminal, resisted=not original_damage)
    assert effect['damage_roll'] == opening['damage_roll']
    assert not terminal.get('pending_counterspell') and combat.current_turn_index == 1
    assert get_turn_state(combat, ally.id)['attacks_made'] == 2 and planner.await_count == 1
    assert observer.spell_slots == {'3rd': int(decline)}
    assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
    raw = session.game_state['enemies'][0]
    assert raw['hp_current'] == 100 - expected_damage and raw['spell_slots'] == {'1st': 0}, (
        mode, raw['hp_current'], raw['spell_slots'], expected_damage, rolls)
    assert ('fire_resistance' in raw['conditions']) is not original_damage
    if nested:
        rival = session.game_state['enemies'][1]
        assert rival['hp_current'] == 100 and rival['spell_slots'] == {'3rd': 0}
        assert get_turn_state(combat, rival_id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, 'allied-active-terminal-exact-replay', url + '/ai-turn', host, ai) == terminal
    assert await request(client, 'allied-active-reply-exact-replay', url + '/reaction', guest, reply) == answered
    assert await snapshot(db_session, session, combat, ally, observer) == end
    assert planner.await_count == 1 and rolls == both



async def test_allied_weapon_own_turn_rider_flows_through_enemy_absorption(client, db_session,
        active_battle, recorded_dice, monkeypatch):
    from tests.absorb_elements_helpers import prime_absorb_rider

    session, host_character, combat, host, ward, ally, _ = active_battle
    ally.user_id = host_character.user_id
    observer, guest = await add_counter_guest(db_session, session, combat, ally, position=6)
    ally.char_class, ally.level, ally.subclass = 'Fighter', 5, 'Eldritch Knight'
    ally.ability_scores = {**ally.ability_scores, 'str': 16}
    ally.derived = {**calc_derived('Fighter', 5, ally.ability_scores, ally.subclass), 'hp_max': 30}
    ally.known_spells, ally.spell_slots = ['Absorb Elements'], {'1st': 0}
    ally.equipment = {'weapons': [{'name': 'Test blade', 'damage': '1d8', 'damage_type': 'slashing',
        'type': 'melee', 'equipped': True}]}
    absorber, = deepcopy(session.game_state['enemies'])
    enemy_id = absorber['id']
    absorber.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1}, conditions=[], equipment={}, class_resources={})
    absorber['derived'] = {**absorber['derived'], 'ac': 14, 'resistances': [], 'damage_resistances': []}
    session.game_state = {**session.game_state, 'enemies': [absorber]}
    combat.entity_positions = {ally.id: {'x': 5, 'y': 5}, enemy_id: {'x': 6, 'y': 5},
        observer.id: {'x': 6, 'y': 6}, host_character.id: {'x': 4, 'y': 5}, ward.id: {'x': 4, 'y': 6}}
    combat.turn_order = [{'character_id': row.id, 'name': row.name, 'is_player': row.is_player}
        for row in (ally, host_character, observer, ward)] + [
        {'character_id': enemy_id, 'name': absorber['name'], 'is_enemy': True}]
    combat.current_turn_index, combat.turn_states = 0, {}
    set_character_control(session, host_character, user_id=session.user_id)
    set_character_control(session, ward, user_id=session.user_id)
    prime_absorb_rider(ally, combat, 'acid')
    await db_session.commit()

    control = await request(client, 'delegate the charged knight',
        f'/game/sessions/{session.id}/characters/{ally.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': enemy_id,
        'action_name': 'Test blade', 'reason': 'Use the blade.', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=[None]))
    queue, rolls = recorded_dice
    queue(d20=[12, 14], damage=[6, 6, 5])
    url = f'/game/combat/{session.id}'
    turn = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'charged knight original turn', url+'/ai-turn', host, turn)
    assert opening['pending_counterspell'], opening
    assert rolls == [(20, 12), (8, 6), (6, 6)]
    assert await request(client, 'original turn while waiting', url+'/ai-turn', host, turn) == opening
    board = await request(client, 'authorized enemy absorption response', url, guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    reply = choice(observer, combat, prompt, 'decline')
    reaction = await request(client, 'retain the enemy absorption', url+'/reaction', guest, reply)
    assert reaction['target_new_hp'] == 88
    terminal = await request(client, 'finish charged knight turn', url+'/ai-turn', host, turn)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert terminal['damage'] == 20 and session.game_state['enemies'][0]['hp_current'] == 80
    assert 'absorb_elements' not in ally.class_resources and ally.spell_slots == {'1st': 0}
    effect, = terminal['enemy_weapon_absorptions']
    typed = {part['damage_type']: part['damage_after_resistance'] for part in effect['damage_resolution_components']}
    assert typed == {'slashing': 9, 'acid': 3}
    assert await request(client, 'terminal ally turn replay', url+'/ai-turn', host, turn) == terminal
    assert await request(client, 'decline replay', url+'/reaction', guest, reply) == reaction
    assert rolls == [(20, 12), (8, 6), (6, 6), (20, 14), (8, 5)]
    assert decision.await_count == 1
