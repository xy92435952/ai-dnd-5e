"""An NPC multiattack keeps its paid hit while the defender chooses a save aid."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_ready_laughter import scene
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case', ['bardic', 'indomitable', 'two_hits', 'immune', 'armor', 'armor_absorb', 'stale_source'])
async def test_enemy_multiattack_waits_on_each_paid_laughter_damage(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, defender, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    caster.level, caster.char_class = 5, 'Wizard'
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter']
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Component Pouch']}
    defender.char_class, defender.level, defender.hp_current = 'Fighter', 9, 40
    defender.derived = {'hp_max': 40, 'ac': 12, 'speed': 30, 'saving_throws': {'wis': 0}}
    if case == 'immune':
        defender.derived = {**defender.derived, 'immunities': ['slashing']}
    defender.class_resources = {'indomitable_remaining': 0}
    defender.spell_slots, defender.known_spells, defender.prepared_spells = {}, [], []
    combat.turn_order = sorted(combat.turn_order,
        key=lambda row: (caster.id, enemy_id, defender.id).index(row['character_id']))
    combat.current_turn_index, combat.turn_states = 0, {}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, defender.id: {'x': 5, 'y': 5}, enemy_id: {'x': 6, 'y': 5}}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=60, known_spells=[], prepared_spells=[], spell_slots={}, multiattack=2,
        actions=[{'id': 'claw', 'name': 'Claw', 'type': 'Melee Weapon Attack', 'attack_bonus': 6,
            'damage_dice': '1d6', 'damage_type': 'slashing', 'reach': 5}])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    decision = AsyncMock(return_value={'action_type': 'attack', 'action_name': 'Claw',
        'target_id': defender.id, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2])
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': 'Hideous Laughter', 'spell_level': 1, 'target_ids': [defender.id]})
    for row in (defender, combat, session):
        await db_session.refresh(row)
    assert set(defender.conditions) == {'poisoned', 'prone', 'incapacitated'}
    defender.class_resources = {**defender.class_resources,
        'indomitable_remaining': int(case in {'indomitable', 'two_hits'})}
    if case != 'two_hits':
        defender.class_resources = {**defender.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    armor = case.startswith('armor')
    if armor:
        apply_armor_of_agathys_to_character(defender, spell_level=1)
    if case == 'armor_absorb':
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(char_class='Wizard', known_spells=['Absorb Elements'],
            prepared_spells=['Absorb Elements'], spell_slots={'1st': 1}, equipment={})
        session.game_state = {**session.game_state, 'enemies': enemies}
    combat.current_turn_index = 1
    await db_session.commit()

    faces = {
        'indomitable': [12, 8, 5, 4, 19, 13, 9],
        'two_hits': [12, 8, 5, 4, 13, 9, 8, 6, 19],
        'immune': [12, 8, 13, 9],
    }.get(case, [12, 8, 12, 9, 13, 9])
    uses_bardic = case not in {'immune', 'two_hits'}
    spends_bardic = uses_bardic and case != 'stale_source'
    combat_server_dice(d20=faces, damage=[4, 4, 3] if spends_bardic else [4, 3])
    dice = dice_spy(monkeypatch)
    command = turn(combat)

    async def choose(key, kind):
        assert key not in (await view(client, session, host))['turn_states'].get(defender.id, {})
        board = await view(client, session, owner)
        assert 'pending_ai_weapon_control_save' not in str(board)
        prompt = board['turn_states'][defender.id][key]
        assert prompt['damage_applied'] and 'continuation' not in prompt
        return {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}

    waiting = await post(client, session, host, 'ai-turn', command)
    if case == 'immune':
        settled = waiting
    else:
        assert waiting['pending_after_damage'] and waiting['reaction_prompt'] is None
        assert waiting['damage'] == 4 and waiting['target_new_hp'] == (40 if armor else 36)
        if case == 'armor_absorb':
            assert waiting['target_state']['retaliation']['enemy_absorption']['reaction_spent']
        assert await post(client, session, host, 'ai-turn', command) == waiting
        assert [call.args[1] for call in dice.call_args_list] == [20, 20, 6, 20, 20]
        first = await choose(BARDIC if uses_bardic else INDOMITABLE,
            'bardic_spell_save' if uses_bardic else 'decline')
        await post(client, session, host, 'reaction', first, status=403)
        await post(client, session, owner, 'reaction', {**first, 'target_id': caster.id}, status=409)
        if case == 'stale_source':
            await db_session.refresh(defender)
            defender.conditions = [key for key in defender.conditions if key != 'incapacitated']
            defender.condition_durations = {key: value for key, value in defender.condition_durations.items()
                if key != 'incapacitated'}
            await db_session.commit()
        if case == 'bardic':
            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('weapon save response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='weapon save response lost'):
                    await post(client, session, owner, 'reaction', first)
        answer = await post(client, session, owner, 'reaction', first)
        assert await post(client, session, owner, 'reaction', first) == answer
        if spends_bardic:
            assert answer['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
        if case == 'indomitable':
            assert answer['pending_after_damage']
            choice = await choose(INDOMITABLE, 'indomitable')
            answered = await post(client, session, owner, 'reaction', choice)
            assert answered['reaction_effect']['save']['indomitable']['rolled_result'] == 19
            assert not (await post(client, session, owner, 'reaction', first))['pending_after_damage']
        settled = await post(client, session, host, 'ai-turn', command)
        if case == 'two_hits':
            assert settled['pending_after_damage'] and settled['damage'] == 7 and settled['target_new_hp'] == 33
            assert settled['attack_result']['d20'] == 13
            second = await choose(INDOMITABLE, 'indomitable')
            assert second['pending_reaction_id'] != first['pending_reaction_id']
            second_answer = await post(client, session, owner, 'reaction', second)
            assert second_answer['reaction_effect']['save']['indomitable']['rolled_result'] == 19
            settled = await post(client, session, host, 'ai-turn', command)
        assert await post(client, session, host, 'ai-turn', command) == settled

    assert not settled.get('pending_after_damage') and settled['next_turn_index'] == 2
    assert settled['damage'] == (0 if case == 'immune' else 7)
    assert settled['attack_result']['d20'] == 12
    for row in (defender, caster, combat, session):
        await db_session.refresh(row)
    assert decision.await_count == 1
    assert defender.hp_current == (38 if armor else 40 if case == 'immune' else 33)
    assert set(defender.conditions) == ({'poisoned', 'prone', 'incapacitated'} if case == 'immune' else {'poisoned', 'prone'})
    assert caster.spell_slots == {'1st': 1}
    assert get_turn_state(combat, enemy_id)['attacks_made'] == 2
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == {'armor': 50, 'armor_absorb': 56}.get(case, 60)
    if case == 'armor_absorb':
        assert enemy['spell_slots'] == {'1st': 0} and get_turn_state(combat, enemy_id)['reaction_used']
    if case == 'stale_source':
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == 1
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    saves = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'condition_damage_save']
    assert [row['ended'] for row in saves] == {
        'immune': [], 'two_hits': [False, True], 'stale_source': [False]}.get(case, [True])
    if case == 'stale_source':
        assert saves[0]['source_status'] == 'unavailable'
    assert all(row['save']['ability'] == 'wis' and row['save']['dc'] == 15 for row in saves)
    assert sum(call.args[1] == 20 for call in dice.call_args_list) == len(faces)
    assert sum(call.args[1] == 6 for call in dice.call_args_list) == 2 + int(spends_bardic)
