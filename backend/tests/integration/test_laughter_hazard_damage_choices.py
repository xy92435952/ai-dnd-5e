"""Ground damage and a control-effect save each own one set of dice."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.combat_movement_frame_service import movement_frame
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


@pytest.mark.parametrize('case', ['move', 'ground_save', 'two_contacts', 'immune',
    'turn_start', 'turn_start_ground_save', 'ai_start', 'ai_start_ground_save', 'source_ended'])
async def test_hazard_damage_and_laughter_keep_separate_saves_and_receipts(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, defender, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    ai_turn = case.startswith('ai_start')
    starts_turn = case.startswith('turn_start') or ai_turn
    danger_save = case.endswith('ground_save')
    hazard = {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire'}
    if danger_save:
        hazard.update(save_dc=12, save_ability='dex', half_on_save=True)
    caster.level, caster.char_class = 5, 'Wizard'
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter']
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Component Pouch']}
    defender.char_class, defender.level, defender.hp_current = 'Fighter', 9, 40
    defender.derived = {'hp_max': 40, 'ac': 12, 'speed': 30, 'saving_throws': {'wis': 0, 'dex': 0}}
    if case == 'immune':
        defender.derived = {**defender.derived, 'immunities': ['fire']}
    defender.class_resources = {'indomitable_remaining': 0}
    defender.spell_slots, defender.known_spells, defender.prepared_spells = {}, [], []
    order = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [order[caster.id], order[defender.id], order[enemy_id]]
    if ai_turn:
        combat.turn_order = [order[caster.id], order[enemy_id], order[defender.id]]
    combat.current_turn_index, combat.turn_states = 0, {}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, defender.id: {'x': 5, 'y': 5}, enemy_id: {'x': 12, 'y': 5}}
    combat.grid_data = {'5_5' if starts_turn else '6_5': hazard}
    if case == 'two_contacts':
        combat.grid_data = {**combat.grid_data, '7_5': {**hazard, 'label': 'Second fire jet'}}
    await db_session.commit()

    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2])
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': 'Hideous Laughter', 'spell_level': 1, 'target_ids': [defender.id]})
    for row in (defender, combat):
        await db_session.refresh(row)
    assert set(defender.conditions) == {'poisoned', 'prone', 'incapacitated'}
    has_bardic = case != 'two_contacts'
    defender.class_resources = {**defender.class_resources, 'indomitable_remaining': int(danger_save or not has_bardic)}
    if has_bardic:
        defender.class_resources = {**defender.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    if not starts_turn or ai_turn:
        combat.current_turn_index = 1
    if ai_turn:
        planner = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
    await db_session.commit()

    faces = {'two_contacts': [8, 4, 7, 5, 19], 'immune': []}.get(case,
        [3, 6, 4, 19] if danger_save else [12, 8])
    combat_server_dice(d20=faces or [1], damage=[5, 3] if not has_bardic else [5, 4])
    dice = dice_spy(monkeypatch)
    command = {**turn(combat), 'request_id': str(uuid4())}
    root, operator = ('end-turn', host) if starts_turn else ('move', owner)
    if ai_turn:
        root = 'ai-turn'
        command.pop('request_id')
    if not starts_turn:
        command.update(entity_id=defender.id, to_x=7, to_y=5)

    async def choice(key, kind, *, paid):
        assert key not in (await view(client, session, host))['turn_states'].get(defender.id, {})
        board = await view(client, session, owner)
        assert 'hazard_control_checkpoint' not in str(board) and 'hazard_parent' not in str(board)
        prompt = board['turn_states'][defender.id][key]
        assert bool(prompt.get('damage_applied')) is paid and 'continuation' not in prompt
        return {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}

    if case == 'turn_start':
        from services.ws_manager import ws_manager
        sent = AsyncMock()
        monkeypatch.setattr(ws_manager, 'send_to_user', sent)
        monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, defender.user_id]))
    opening = await post(client, session, operator, root, command)
    if case == 'turn_start':
        views = {call.args[1]: call.args[2] for call in sent.await_args_list if call.args[2].get('pending_after_damage')}
        assert set(views) == {caster.user_id, defender.user_id}
        assert views[caster.user_id].get('reaction_prompt') is None
        assert views[defender.user_id]['reaction_prompt']['damage_applied']
        assert all('hazard_parent' not in str(event) for event in views.values())
    if danger_save:
        assert opening['pending_save'] and not opening.get('pending_after_damage')
        await db_session.refresh(defender)
        assert defender.hp_current == 40
        initial = await choice(INDOMITABLE, 'decline', paid=False)
        answer = await post(client, session, owner, 'reaction', initial)
        assert answer['reaction_effect']['save']['d20'] == 3
        opening = await post(client, session, operator, root, command)

    if case != 'immune':
        assert opening['pending_after_damage'] and opening['pending_save']
        assert opening.get('pending_movement', False) is not starts_turn
        await db_session.refresh(combat)
        await db_session.refresh(defender)
        token = turn(combat)['expected_turn_token']
        assert defender.hp_current == 35 and 'incapacitated' in defender.conditions
        assert combat.entity_positions[defender.id] == {'x': 5 if starts_turn else 6, 'y': 5}
        assert await post(client, session, operator, root, command) == opening
        first = await choice(BARDIC if has_bardic else INDOMITABLE,
            'bardic_spell_save' if has_bardic else 'decline', paid=True)
        await post(client, session, host, 'reaction', first, status=403)
        await post(client, session, owner, 'reaction', {**first, 'target_id': caster.id}, status=409)
        if case == 'source_ended':
            defender.conditions = [key for key in defender.conditions if key != 'incapacitated']
            defender.condition_durations = {key: value for key, value in defender.condition_durations.items()
                if key != 'incapacitated'}
            await db_session.commit()
        if case == 'move':
            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('hazard response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='hazard response lost'):
                    await post(client, session, owner, 'reaction', first)
        answer = await post(client, session, owner, 'reaction', first)
        assert await post(client, session, owner, 'reaction', first) == answer
        assert answer['reaction_effect']['type'] == 'condition_damage_save_choice'
        if has_bardic and case != 'source_ended':
            assert answer['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
        if danger_save or case == 'two_contacts':
            assert answer['pending_after_damage']
            second = await choice(INDOMITABLE, 'indomitable', paid=True)
            assert second['pending_reaction_id'] != first['pending_reaction_id']
            answer = await post(client, session, owner, 'reaction', second)
            assert answer['reaction_effect']['save']['indomitable']['rolled_result'] == 19
            assert answer['dice_roll']['label'] == '不屈：受伤豁免'
            previous = await post(client, session, owner, 'reaction', first)
            assert not previous['pending_save'] and not previous['pending_after_damage']
        assert not answer['pending_save'] and not answer['pending_after_damage']
        if case == 'turn_start':
            views = {call.args[1]: call.args[2] for call in sent.await_args_list}
            assert all(not event.get('pending_after_damage') and event.get('reaction_prompt') is None
                for event in views.values())
        result = await post(client, session, operator, root, command)
        assert await post(client, session, operator, root, command) == result
        if starts_turn:
            assert result['turn_start_hazard'] == answer['turn_start_hazard']
        else:
            assert result == answer['movement_result']
        if danger_save:
            earlier = await post(client, session, owner, 'reaction', initial)
            assert not earlier['pending_save'] and not earlier['pending_after_damage']
            assert earlier['reaction_effect']['save']['ability'] == 'dex'
    else:
        result = opening

    assert not result.get('pending_save') and not result.get('pending_movement') and not result.get('pending_after_damage')
    hazards = [result['turn_start_hazard']] if starts_turn else result['hazard_results']
    assert [row['final_damage'] for row in hazards] == {'immune': [0], 'two_contacts': [5, 3]}.get(case, [5])
    if danger_save:
        assert hazards[0]['saving_throw']['ability'] == 'dex' and hazards[0]['saving_throw']['d20'] == 3
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
    assert defender.hp_current == {'immune': 40, 'two_contacts': 32}.get(case, 35)
    assert set(defender.conditions) == ({'poisoned', 'prone', 'incapacitated'} if case == 'immune' else {'poisoned', 'prone'})
    assert not get_turn_state(combat, defender.id).get('reaction_used')
    if starts_turn:
        assert turn(combat)['expected_turn_token'] == token
        if ai_turn:
            assert planner.await_count == 1
    else:
        assert result['x'] == 7 and result['movement_cost'] == 4 and not result['stood_up']
        assert movement_frame(combat, defender.id) is None
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    saves = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'condition_damage_save']
    expected = {'two_contacts': [False, True], 'immune': [], 'source_ended': [False]}.get(case, [True])
    if case == 'source_ended':
        assert saves[0]['source_status'] == 'unavailable'
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == 1
    assert [row['ended'] for row in saves] == expected
    assert [row['condition_damage_save']['ended'] for row in hazards if row['final_damage']] == expected
    assert all(row['save']['ability'] == 'wis' and row['save']['dc'] == 15 for row in saves)
    assert [call.args[1] for call in dice.call_args_list].count(20) == len(faces)
    assert [call.args[1] for call in dice.call_args_list].count(6) == (1 if case in {'immune', 'source_ended'} else 2)
