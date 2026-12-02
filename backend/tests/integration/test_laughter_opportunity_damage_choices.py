"""A paid opportunity attack can pause a crawl for Laughter's repeat save."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import PENDING_MOVE
from services.combat_turn_state_service import get_turn_state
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


@pytest.mark.parametrize('case', ['bardic', 'two_resources', 'two_attackers', 'immune', 'sentinel', 'protection'])
async def test_crawl_keeps_paid_steps_and_opportunity_damage_while_repeat_save_waits(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, mover, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    caster.level, caster.char_class = 5, 'Wizard'
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter']
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Component Pouch']}
    mover.char_class, mover.level, mover.hp_current = 'Fighter', 9, 40
    mover.derived = {'hp_max': 40, 'ac': 12, 'speed': 30, 'saving_throws': {'wis': 0}}
    if case == 'immune':
        mover.derived = {**mover.derived, 'immunities': ['slashing']}
    mover.class_resources = {'indomitable_remaining': 0}
    mover.spell_slots, mover.known_spells, mover.prepared_spells = {}, [], []
    order = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [order[caster.id], order[mover.id], order[enemy_id]]
    combat.current_turn_index, combat.turn_states = 0, {}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, mover.id: {'x': 5, 'y': 5}, enemy_id: {'x': 5, 'y': 4}}
    combat.grid_data = {'7_5': 'difficult'}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=60, known_spells=[], prepared_spells=[], spell_slots={},
        traits=['Sentinel'] if case == 'sentinel' else [],
        actions=[{'id': 'claw', 'name': 'Claw', 'type': 'Melee Weapon Attack', 'attack_bonus': 6,
            'damage_dice': '1d6', 'damage_type': 'slashing', 'reach': 5}])
    second_id = 'second-laughter-opportunity'
    if case == 'two_attackers':
        enemies.append({**deepcopy(enemies[0]), 'id': second_id, 'name': 'Second guard'})
        combat.entity_positions = {**combat.entity_positions, second_id: {'x': 5, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': second_id, 'name': 'Second guard', 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    if case == 'protection':
        guard = await companion(db_session, session, caster)
        guard.name, guard.fighting_style = 'Shield guard', 'Protection'
        guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
        guard.derived = calc_derived('Fighter', 1, guard.ability_scores, fighting_style='Protection')
        set_character_control(session, guard, user_id=caster.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [mover.id, guard.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': guard.id, 'name': guard.name}]
        combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 6, 'y': 6}}
    await db_session.commit()

    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2])
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': 'Hideous Laughter', 'spell_level': 1, 'target_ids': [mover.id]})
    for row in (mover, combat):
        await db_session.refresh(row)
    assert set(mover.conditions) == {'poisoned', 'prone', 'incapacitated'}
    uses_bardic = case != 'two_attackers'
    mover.class_resources = {**mover.class_resources,
        'indomitable_remaining': int(case in {'two_resources', 'two_attackers'})}
    if uses_bardic:
        mover.class_resources = {**mover.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    combat.current_turn_index = 1
    await db_session.commit()

    faces = {
        'two_resources': [12, 8, 5, 4, 19],
        'two_attackers': [12, 8, 5, 4, 13, 9, 7, 6, 19],
        'immune': [12, 8],
        'protection': [12, 12, 9],
    }.get(case, [12, 8, 12, 9])
    combat_server_dice(d20=faces, damage=[4, 3] if case == 'two_attackers' else [4, 4])
    dice = dice_spy(monkeypatch)
    command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': mover.id,
        'path': [{'x': 6, 'y': 5}, {'x': 7, 'y': 5}], 'to_x': 7, 'to_y': 5}

    async def choose(key, kind):
        assert key not in (await view(client, session, host))['turn_states'].get(mover.id, {})
        board = await view(client, session, owner)
        assert 'pending_opportunity_control_save' not in str(board)
        prompt = board['turn_states'][mover.id][key]
        assert prompt['damage_applied'] and 'continuation' not in prompt
        return {'combat_id': combat.id, 'character_id': mover.id, 'target_id': mover.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}

    if case == 'two_resources':
        from services.ws_manager import ws_manager
        sent = AsyncMock()
        monkeypatch.setattr(ws_manager, 'send_to_user', sent)
        monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, mover.user_id]))
    opening = await post(client, session, owner, 'move', command)
    if case == 'two_resources':
        views = {call.args[1]: call.args[2] for call in sent.await_args_list if call.args[2].get('pending_after_damage')}
        assert set(views) == {caster.user_id, mover.user_id}
        assert views[caster.user_id].get('reaction_prompt') is None
        assert views[mover.user_id]['reaction_prompt']['pending_reaction_id'] == opening['reaction_prompt']['pending_reaction_id']
        assert all('pending_opportunity_control_save' not in str(event) for event in views.values())
    if case == 'protection':
        assert opening['pending_movement'] and opening['reaction_prompt'] is None and not dice.call_count
        protect = (await view(client, session, host))['turn_states'][guard.id]['pending_protection']
        guard_choice = {'combat_id': combat.id, 'character_id': guard.id, 'target_id': enemy_id,
            'pending_reaction_id': protect['pending_reaction_id'], 'reaction_type': 'protection'}
        await post(client, session, owner, 'reaction', guard_choice, status=403)
        guarded = await post(client, session, host, 'reaction', guard_choice)
        assert guarded['pending_after_damage'] and guarded['reaction_prompt'] is None
        opening = await post(client, session, owner, 'move', command)
    if case != 'immune':
        assert opening['pending_movement'] and opening.get('pending_after_damage'), opening.get('reaction_prompt')
        assert 'continuation' not in opening['reaction_prompt']
        assert opening['x'] == 6 and opening['movement_cost'] == 2
        assert opening['opportunity_attacks'][0]['damage'] == 4
        assert await post(client, session, owner, 'move', command) == opening
        await post(client, session, owner, 'move', {**command, 'request_id': str(uuid4())}, status=409)
        assert [call.args[1] for call in dice.call_args_list] == (
            [20, 6, 20, 20] if case == 'protection' else [20, 20, 6, 20, 20])
        await db_session.refresh(mover)
        assert mover.hp_current == 36 and 'incapacitated' in mover.conditions
        first = await choose(BARDIC if uses_bardic else INDOMITABLE,
            'bardic_spell_save' if uses_bardic else 'decline')
        await post(client, session, host, 'reaction', first, status=403)
        await post(client, session, owner, 'reaction', {**first, 'target_id': caster.id}, status=409)
        if case == 'bardic':
            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('opportunity response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='opportunity response lost'):
                    await post(client, session, owner, 'reaction', first)
        answer = await post(client, session, owner, 'reaction', first)
        assert await post(client, session, owner, 'reaction', first) == answer
        if uses_bardic:
            assert answer['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
        if case in {'two_resources', 'two_attackers'}:
            assert answer['pending_movement'] and answer['pending_after_damage']
            second = await choose(INDOMITABLE, 'indomitable')
            assert second['pending_reaction_id'] != first['pending_reaction_id']
            answer = await post(client, session, owner, 'reaction', second)
            assert answer['reaction_effect']['save']['indomitable']['rolled_result'] == 19
            replay = await post(client, session, owner, 'reaction', first)
            assert not replay['pending_movement'] and not replay['pending_after_damage']
        assert not answer['pending_movement'] and not answer['pending_after_damage']
        if case == 'two_resources':
            published = {call.args[1]: call.args[2] for call in sent.await_args_list}
            assert all(not event.get('pending_after_damage') and event.get('reaction_prompt') is None
                for event in published.values())
        result = await post(client, session, owner, 'move', command)
        assert result == answer['movement_result']
        if case == 'protection':
            guarded = await post(client, session, host, 'reaction', guard_choice)
            assert not guarded['pending_movement'] and not guarded['pending_after_damage']
            assert guarded['movement_result']['opportunity_attacks'][0]['attack_result']['protection']
    else:
        result = opening

    assert not result.get('pending_movement') and not result.get('pending_after_damage')
    assert result['movement_cost'] == (2 if case == 'sentinel' else 5)
    assert not result['stood_up']
    assert result['x'] == (6 if case == 'sentinel' else 7)
    assert [hit['damage'] for hit in result['opportunity_attacks']] == (
        [4, 3] if case == 'two_attackers' else [0 if case == 'immune' else 4])
    assert all('pending_opportunity_control_save' not in str(hit) for hit in result['opportunity_attacks'])
    for row in (mover, caster, combat, session):
        await db_session.refresh(row)
    assert caster.spell_slots == {'1st': 1}
    assert PENDING_MOVE not in get_turn_state(combat, mover.id)
    assert get_turn_state(combat, enemy_id)['reaction_used']
    if case == 'two_attackers':
        assert get_turn_state(combat, second_id)['reaction_used']
    if case == 'protection':
        assert get_turn_state(combat, guard.id)['reaction_used']
    assert mover.hp_current == {'immune': 40, 'two_attackers': 33}.get(case, 36)
    assert set(mover.conditions) == ({'poisoned', 'prone', 'incapacitated'} if case == 'immune' else {'poisoned', 'prone'})
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    saves = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'condition_damage_save']
    expected = {'immune': [], 'two_attackers': [False, True]}.get(case, [True])
    assert [row['ended'] for row in saves] == expected
    assert [hit['incoming_attack']['condition_damage_save']['ended']
        for hit in result['opportunity_attacks'] if hit['damage']] == expected
    assert [call.args[1] for call in dice.call_args_list].count(20) == len(faces)
    assert [call.args[1] for call in dice.call_args_list].count(6) == (1 if case == 'immune' else 2)
