"""Scorching Ray can pause between its paid hits for Laughter's repeat save."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import PENDING_MOVE
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_ready_laughter import scene
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_mending_targets import companion
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
RAY = 'Scorching Ray'


@pytest.mark.parametrize('case', ['player_bardic', 'ai_two_saves', 'ready_player', 'ready_enemy',
    'miss_then_bardic', 'lost_response', 'stale_source', 'zero_damage'])
async def test_scorching_ray_keeps_each_damage_save_with_its_ray(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, defender, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    caster.level, caster.char_class = 5, 'Wizard'
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter', RAY]
    caster.spell_slots, caster.equipment = {'1st': 2, '2nd': 2}, {'gear': ['Component Pouch']}
    defender.char_class, defender.level, defender.hp_current = 'Fighter', 9, 40
    defender.derived = {**defender.derived, 'hp_max': 40, 'ac': 12, 'saving_throws': {'wis': 0}}
    if case == 'zero_damage':
        defender.derived = {**defender.derived, 'immunities': ['fire']}
    defender.class_resources = {'indomitable_remaining': 0}
    defender.spell_slots, defender.known_spells, defender.prepared_spells = {}, [], []
    actors = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [actors[identity] for identity in (caster.id, defender.id, enemy_id)]
    combat.current_turn_index, combat.turn_states = 0, {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, defender.id: {'x': 5, 'y': 5}, enemy_id: {'x': 9, 'y': 5}}
    await db_session.commit()
    for module in ('spell_rolls', 'ai_turn_spell'):
        monkeypatch.setattr(f'api.combat.{module}.narrate_action', AsyncMock(return_value=None))

    pattern = {
        'ai_two_saves': [17, 10, 7, 5, 17, 10, 8, 6, 19, 17, 10],
        'ready_player': [17, 10, 7, 5, 19, 17, 10, 17, 10],
        'ready_enemy': [17, 10, 7, 5, 19, 17, 10, 17, 10],
        'miss_then_bardic': [15, 1, 17, 10, 12, 9, 17, 10],
        'zero_damage': [17, 10, 17, 10, 17, 10],
    }.get(case, [17, 10, 12, 9, 17, 10, 17, 10])
    uses_bardic = case not in {'ready_player', 'ready_enemy'}
    damage_faces = [3, 3, 4, 3, 3, 3, 3] if uses_bardic and case not in {'stale_source', 'zero_damage'} else [3]
    combat_server_dice(d20=[2, *pattern], damage=damage_faces)
    dice = dice_spy(monkeypatch)
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': 'Hideous Laughter', 'spell_level': 1, 'target_ids': [defender.id]})
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    assert set(defender.conditions) == {'poisoned', 'prone', 'incapacitated'}

    # Start the damage action without inserting an end-of-turn save for the defender.
    combat.turn_states = {}
    defender.class_resources = {**defender.class_resources,
        'indomitable_remaining': int(case in {'ai_two_saves', 'ready_player', 'ready_enemy'})}
    if uses_bardic:
        defender.class_resources = {**defender.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    if case in {'ai_two_saves', 'ready_enemy'}:
        enemies = deepcopy(session.game_state['enemies'])
        enemy = enemies[0]
        enemy.update(level=5, char_class='Wizard', known_spells=[RAY], prepared_spells=[RAY], spell_slots={'2nd': 1},
            derived={**enemy['derived'], 'spell_attack_bonus': 6})
        session.game_state = {**session.game_state, 'enemies': enemies}
        if case == 'ai_two_saves':
            combat.current_turn_index = 2
            decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': RAY, 'target_id': defender.id,
                'spell_level': 2, '_planned': True})
            monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
        else:
            from services.combat_ready_action_service import build_ready_spell_payload
            readied = build_ready_spell_payload(actor_id=enemy_id, actor_name=enemy['name'], target_id=defender.id,
                target_name=defender.name, spell_name=RAY, spell_level=2, slot_already_consumed=True,
                slot_key='2nd', slots_remaining=1)
            enemy['concentration'] = readied['concentration_spell_name']
            combat.turn_states = {enemy_id: {'action_used': True, 'ready_action': readied}}
            combat.current_turn_index = 1
    if case == 'ready_player':
        attacker = await companion(db_session, session, caster)
        attacker.char_class, attacker.level = 'Wizard', 5
        attacker.known_spells = attacker.prepared_spells = [RAY]
        attacker.spell_slots, attacker.equipment = {'2nd': 2}, {'gear': ['Component Pouch']}
        set_character_control(session, attacker, user_id=caster.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [defender.id, attacker.id]}
        combat.turn_order = [combat.turn_order[0], {'character_id': attacker.id, 'name': attacker.name,
            'is_player': False}, *combat.turn_order[1:]]
        combat.current_turn_index = 1
        combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 3, 'y': 5}}
    await db_session.commit()

    if case == 'ai_two_saves':
        endpoint, command, operator = 'ai-turn', turn(combat), host
        waiting = await post(client, session, operator, endpoint, command)
    elif case in {'ready_player', 'ready_enemy'}:
        if case == 'ready_player':
            await post(client, session, host, 'ready-action', {'entity_id': attacker.id, 'action_type': 'spell',
                'target_id': defender.id, 'trigger': 'target_moves', 'spell_name': RAY, 'spell_level': 2,
                'expected_turn_token': turn(combat)['expected_turn_token']})
            await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
            await db_session.refresh(combat)
        endpoint, operator = 'move', owner
        command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': defender.id, 'to_x': 7, 'to_y': 5}
        waiting = await post(client, session, operator, endpoint, command)
        assert waiting['pending_movement'], {key: waiting.get(key) for key in ('blocked_by', 'narration', 'ready_action_results')}
        if case == 'ready_player':
            prompt = (await view(client, session, host))['turn_states'][attacker.id]['pending_ready_trigger']
            release = {'combat_id': combat.id, 'character_id': attacker.id, 'reaction_type': 'ready_spell',
                'target_id': defender.id, 'pending_reaction_id': prompt['pending_reaction_id']}
            waiting = await post(client, session, host, 'reaction', release)
            assert waiting['pending_movement']
    else:
        prepared = await post(client, session, host, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': RAY, 'spell_level': 2, 'target_ids': [defender.id] * 3})
        endpoint, command, operator = 'spell-confirm', {'pending_spell_id': prepared['pending_spell_id']}, host
        waiting = await post(client, session, operator, endpoint, command)

    async def option(key, ray):
        host_state = (await view(client, session, host))['turn_states'].get(defender.id, {})
        assert key not in host_state
        owned = (await view(client, session, owner))['turn_states'][defender.id][key]
        assert 'continuation' not in owned and owned['applied_damage'] == 6
        assert owned['ray_progress'] == {'current': ray, 'total': 3}
        if key == BARDIC:
            assert 'save_result' not in owned and 'save_dc' not in owned
        return {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
            'reaction_type': 'bardic_spell_save' if key == BARDIC else 'indomitable', 'pending_reaction_id': owned['pending_reaction_id'],
            **({'indomitable_die': 'other'} if key == INDOMITABLE else {})}

    if case != 'zero_damage':
        assert waiting.get('pending_after_damage') or waiting.get('pending_movement'), {
            key: waiting.get(key) for key in ('action', 'narration', 'reason', 'dice_result', 'damage')}
        key = BARDIC if uses_bardic else INDOMITABLE
        first = await option(key, 2 if case == 'miss_then_bardic' else 1)
        await post(client, session, host, 'reaction', first, status=403)
        await post(client, session, owner, 'reaction', {**first, 'target_id': caster.id}, status=409)
        await db_session.refresh(defender)
        assert defender.hp_current == 34 and 'incapacitated' in defender.conditions
        assert [call.args[1] for call in dice.call_args_list] == (
            [20, 20, 20, *([20, 20] if case == 'miss_then_bardic' else []), 6, 6, 20, 20])
        original = await post(client, session, operator, endpoint, command)
        assert original.get('pending_after_damage') or original.get('pending_movement')
        if case == 'ready_enemy':
            # Earlier movement checkpoints recorded paid crawl cost on the step.
            await db_session.refresh(combat)
            actor_state = get_turn_state(combat, defender.id)
            assert actor_state[PENDING_MOVE]['route'].pop('crawling')
            save_turn_state(combat, defender.id, actor_state)
            await db_session.commit()

        if case == 'stale_source':
            defender.conditions = [key for key in defender.conditions if key != 'incapacitated']
            defender.condition_durations = {key: value for key, value in defender.condition_durations.items() if key != 'incapacitated'}
            await db_session.commit()
        if case == 'lost_response':
            commit = AsyncSession.commit

            async def lose(db):
                await commit(db)
                raise RuntimeError('ray save response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose)
                with pytest.raises(RuntimeError, match='ray save response lost'):
                    await post(client, session, owner, 'reaction', first)
        answer = await post(client, session, owner, 'reaction', first)
        assert answer == await post(client, session, owner, 'reaction', first)
        if uses_bardic and case != 'stale_source':
            assert answer['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
        if case == 'ai_two_saves':
            decline = await option(INDOMITABLE, 1)
            decline['reaction_type'] = 'decline'
            decline.pop('indomitable_die')
            await post(client, session, owner, 'reaction', decline)
            second = await option(INDOMITABLE, 2)
            await db_session.refresh(defender)
            assert defender.hp_current == 28 and 'incapacitated' in defender.conditions
            done = await post(client, session, owner, 'reaction', second)
            assert done['reaction_effect']['save']['indomitable']['rolled_result'] == 19
            retry = await post(client, session, owner, 'reaction', first)
            assert not retry.get('pending_after_damage')
            assert retry['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
            assert decide.await_count == 1

    settled = await post(client, session, operator, endpoint, command)
    assert settled == await post(client, session, operator, endpoint, command)
    assert not settled.get('pending_after_damage') and not settled.get('pending_movement')
    if endpoint == 'move':
        rays = settled['ready_action_results'][0]['dice_detail']['rays']
        if case == 'ready_player':
            released = await post(client, session, host, 'reaction', release)
            assert not released.get('pending_movement') and not released.get('pending_after_damage')
    else:
        rays = settled['dice_result']['dice']['rays'] if endpoint == 'ai-turn' else settled['dice_detail']['rays']
    assert [ray['target_id'] for ray in rays] == [defender.id] * 3
    hits = [0, 6, 6] if case == 'miss_then_bardic' else [0, 0, 0] if case == 'zero_damage' else [6, 6, 6]
    assert [ray['damage'] for ray in rays] == hits
    for row in (defender, caster, combat, session):
        await db_session.refresh(row)
    saves = [row.dice_result for row in (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id)))
        if (row.dice_result or {}).get('type') == 'condition_damage_save']
    assert len(saves) == (2 if case == 'ai_two_saves' else int(case != 'zero_damage'))
    assert defender.hp_current == 40 - sum(hits)
    assert ('incapacitated' in defender.conditions) == (case == 'zero_damage')
    assert {'poisoned', 'prone'} <= set(defender.conditions)
    assert caster.spell_slots == {'1st': 1, '2nd': 2 if endpoint in {'move', 'ai-turn'} else 1}
    if case in {'ready_player', 'ready_enemy'}:
        assert combat.entity_positions[defender.id] == {'x': 7, 'y': 5}, {
            key: settled.get(key) for key in ('blocked_by', 'movement', 'ready_action_results')}
        assert settled['movement_cost'] == 4 and not settled['stood_up']
        if case == 'ready_player':
            await db_session.refresh(attacker)
            assert attacker.spell_slots == {'2nd': 1} and not attacker.concentration
        assert get_turn_state(combat, attacker.id if case == 'ready_player' else enemy_id)['reaction_used']
    if case in {'ai_two_saves', 'ready_enemy'}:
        assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': int(case == 'ready_enemy')}
    if uses_bardic:
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == int(case in {'stale_source', 'zero_damage'})
    assert sum(call.args[1] == 20 for call in dice.call_args_list) == len(pattern) + 1
    assert sum(call.args[1] == 6 for call in dice.call_args_list) == (
        2 * (2 if case == 'miss_then_bardic' else 3) + int(uses_bardic and case not in {'stale_source', 'zero_damage'}))
