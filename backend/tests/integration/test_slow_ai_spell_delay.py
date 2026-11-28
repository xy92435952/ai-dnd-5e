"""Native ASGI acceptance of the AI paid cast across Slow's turn boundary."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import Character, GameLog, SessionMember, User
from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


async def post(client, url, headers, endpoint, payload):
    response = await client.post(f'{url}/{endpoint}', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def turn(combat):
    return {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


@pytest.mark.parametrize('mode', ['immediate', 'complete', 'decline', 'countered', 'incapacitated', 'rays',
    'concentration', 'concentration-decline', 'concentration-countered'])
async def test_slow_enemy_spell_uses_a_paid_snapshot_on_its_next_turn(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, mode):
    session, hero, combat, headers, spell = spell_battle
    rays = mode == 'rays'
    concentration = mode.startswith('concentration')
    spell_name, level = ('Slow', 3) if concentration else ('Scorching Ray', 2) if rays else ('Magic Missile', 1)
    slot = ('1st', '2nd', '3rd')[level - 1]
    can_counter = mode.endswith(('decline', 'countered'))
    countered = mode.endswith('countered')
    hero.level = 7
    hero.known_spells = hero.prepared_spells = (['Slow', 'Counterspell'] if can_counter else ['Slow'])
    hero.spell_slots = {'3rd': 2}
    hero.derived = calc_derived('Wizard', 7, hero.ability_scores)
    hero.hp_current = hero.derived['hp_max']
    enemy = {**session.game_state['enemies'][0], 'name': 'Slow subject', 'char_class': 'Wizard', 'level': 7,
        'known_spells': [spell_name], 'spell_slots': {slot: 2}, 'ability_scores': {'wis': 10},
        'equipment': {'gear': ['Component Pouch']},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_ability': 'int', 'spell_attack_bonus': 8, 'spell_save_dc': 16,
            'ability_modifiers': {'int': 4}}}
    if concentration:
        enemy['concentration'] = 'Bless'
        hero.conditions = ['blessed']
        track_concentration_condition(hero, 'blessed', caster_id=enemy['id'], spell_name='Bless',
            condition_preexisting=False)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    initial_hp = hero.hp_current
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': spell_name,
        'spell_level': level, 'target_id': hero.id, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    slow = await post(client, url, headers, 'spell', {**spell, 'spell_name': 'Slow', 'spell_level': 3, 'aoe_center': '5_5'})
    assert not slow['target_results'][0]['save']['success']
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    root = turn(combat)
    first_roll = 10 if mode == 'immediate' else 11
    combat_server_dice(d20=[first_roll, 20, 18, 18, 18], damage=[3])
    first = await post(client, url, headers, 'ai-turn', root)
    if can_counter:
        assert first['pending_counterspell']
        await db_session.refresh(hero)
        assert hero.hp_current == initial_hp
        reaction = await prompt(client, session, hero, headers)
        if concentration:
            await db_session.refresh(session)
            assert session.game_state['enemies'][0]['concentration'] is None
            assert 'blessed' not in hero.conditions and 'slowed' not in hero.conditions
        intent = choice(hero, combat, reaction, 'counterspell' if countered else 'decline')
        counter = await react(client, session, headers, intent)
        assert counter['damage'] == 0
        repeat = await react(client, session, headers, intent)
        assert repeat == counter
        first = await post(client, url, headers, 'ai-turn', root)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots'] == {slot: 1}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert await post(client, url, headers, 'ai-turn', root) == first
    if mode == 'immediate':
        assert hero.hp_current == initial_hp - 12
    elif countered:
        assert first['spell_result']['dice']['counterspelled']
        assert hero.hp_current == initial_hp
        assert hero.spell_slots['3rd'] == 0
        assert not combat.turn_states['target'].get('_slow_delayed_spell')
    else:
        assert first['spell_result']['dice']['slow_spell_delayed'], first
        assert not first['damage'] and hero.hp_current == initial_hp
        assert 'slowed' not in session.game_state['enemies'][0]['conditions']
        if concentration:
            assert session.game_state['enemies'][0]['concentration'] is None
            assert 'blessed' not in hero.conditions and 'slowed' not in hero.conditions
        if mode == 'incapacitated':
            enemies = deepcopy(session.game_state['enemies'])
            enemies[0]['conditions'] = ['incapacitated']
            session.game_state = {**session.game_state, 'enemies': enemies}
            await db_session.commit()
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        completion = turn(combat)
        assert completion != root
        # The follow-up would choose an unrelated action if the paid spell were lost.
        decide.return_value = {'action_type': 'end_turn', '_planned': True}
        if concentration:
            combat_server_dice(d20=[1])
        final = await post(client, url, headers, 'ai-turn', completion)
        await db_session.refresh(hero)
        await db_session.refresh(combat)
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['spell_slots'] == {slot: 1}
        assert not combat.turn_states['target'].get('_slow_delayed_spell')
        if mode == 'incapacitated':
            assert hero.hp_current == initial_hp and final['damage'] == 0
        elif concentration:
            assert 'slowed' in hero.conditions
            assert session.game_state['enemies'][0]['concentration'] in {'Slow', '缓慢术'}
            assert await post(client, url, headers, 'ai-turn', completion) == final
        else:
            assert hero.hp_current == initial_hp - (18 if rays else 12), final
            if rays:
                assert len(final['spell_result']['dice']['rays']) == 3
            assert await post(client, url, headers, 'ai-turn', completion) == final
        assert await post(client, url, headers, 'ai-turn', root) == first

    assert decide.await_count == 1
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    rolls = [log.dice_result['total'] for log in logs if (log.dice_result or {}).get('slow_spell_delay_check')]
    assert rolls == [first_roll]


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('declared_by_ai', [False, True])
async def test_current_ai_controller_completes_paid_spell_for_same_party_character(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, declared_by_ai):
    session, caster, combat, headers, url, _ = slowed_fighter
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Magic Missile',
        'spell_level': 1, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[11, 20, 20], damage=[3])
    controller_url = f'/game/sessions/{session.id}/characters/{caster.id}'
    if declared_by_ai:
        await post(client, controller_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        root_route, root = 'ai-turn', turn(combat)
        declared = await post(client, url, headers, root_route, root)
        assert declared['spell_result']['dice']['slow_spell_delayed']
    else:
        root_route = 'spell'
        root = {**turn(combat), 'caster_id': caster.id, 'request_id': str(uuid4()),
            'spell_name': 'Magic Missile', 'spell_level': 1, 'target_id': 'target'}
        declared = await post(client, url, headers, root_route, root)
        assert declared['dice_detail']['slow_spell_delayed']
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await post(client, controller_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 1
    assert 'slowed' not in caster.conditions
    decide.return_value = {'action_type': 'end_turn', '_planned': True}
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    completion = turn(combat)
    final = await post(client, url, headers, 'ai-turn', completion)
    assert final['damage'] == 12, final
    assert await post(client, url, headers, 'ai-turn', completion) == final
    assert await post(client, url, headers, root_route, root) == declared
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert caster.spell_slots['1st'] == 1
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'target'
    assert '_slow_ai_player_completion' not in final.get('turn_state', {})
    assert decide.await_count == (2 if declared_by_ai else 1)


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
async def test_ai_handoff_replays_current_human_save_before_finishing_the_paid_turn(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, sample_user):
    session, caster, combat, headers, url, _ = slowed_fighter
    guest = User(id=str(uuid4()), username='slow-ai-save-guest', password_hash='unused')
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
        name='Defender', race='Human', char_class='Fighter', level=9, hp_current=50,
        ability_scores=caster.ability_scores, derived={'hp_max': 50},
        class_resources={'indomitable_remaining': 1}, conditions=[], condition_durations={})
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    caster.char_class, caster.subclass = 'Wizard', None
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Blindness/Deafness']
    db_session.add_all([guest, defender,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id, role='player')])
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    decide = AsyncMock(return_value={'action_type': 'end_turn', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[11, 20, 1, 20])
    root = {**turn(combat), 'caster_id': caster.id, 'request_id': str(uuid4()),
        'spell_name': 'Blindness/Deafness', 'spell_level': 2, 'target_id': defender.id}
    declared = await post(client, url, headers, 'spell', root)
    assert declared['dice_detail']['slow_spell_delayed']
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await post(client, f'/game/sessions/{session.id}/characters/{caster.id}', headers,
        'controller', {'kind': 'ai', 'policy': 'automatic'})
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    completion = turn(combat)
    waiting = await post(client, url, headers, 'ai-turn', completion)
    assert waiting['pending_save'] and not waiting.get('reaction_prompt')
    replay = await post(client, url, headers, 'ai-turn', completion)
    assert replay['pending_save'] and not replay.get('reaction_prompt')
    guest_snapshot = await client.get(url, headers=guest_headers)
    decision = guest_snapshot.json()['turn_states'][defender.id]['pending_indomitable']
    answer = {'character_id': defender.id, 'reaction_type': 'indomitable', 'combat_id': combat.id,
        'pending_reaction_id': decision['pending_reaction_id']}
    assert not (await react(client, session, guest_headers, answer))['pending_save']
    await db_session.refresh(combat)
    assert turn(combat) == completion
    final = await post(client, url, headers, 'ai-turn', completion)
    assert not final.get('pending_save')
    assert await post(client, url, headers, 'ai-turn', completion) == final
    assert await post(client, url, headers, 'spell', root) == declared
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    await db_session.refresh(defender)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'target'
    assert caster.spell_slots['2nd'] == 1
    assert defender.class_resources['indomitable_remaining'] == 0 and 'blinded' not in defender.conditions
    assert decide.await_count == 1
