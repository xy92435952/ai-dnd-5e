"""A single spell injury must wait for the original Laughter save choices."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_ready_laughter import scene
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_mending_targets import companion
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


async def view(client, session, headers):
    response = await client.get(f'/game/combat/{session.id}', headers=headers)
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize('case', ['player_bardic', 'ai_both', 'ready_indomitable', 'zero_damage',
    'lost_reply', 'stale_source', 'sickness_rider'])
async def test_single_spell_damage_preserves_laughter_save_choices(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, defender, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    caster.level = 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.cantrips = ['Fire Bolt']
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter', 'Ray of Sickness']
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Component Pouch']}
    defender.char_class, defender.level, defender.hp_current = 'Fighter', 9, 40
    defender.derived = {**defender.derived, 'hp_max': 40, 'ac': 12, 'saving_throws': {'wis': 0}}
    if case == 'zero_damage':
        defender.derived = {**defender.derived, 'immunities': ['fire']}
    defender.class_resources = {'indomitable_remaining': 0}
    defender.spell_slots, defender.known_spells, defender.prepared_spells = {}, [], []
    enemy, source_turn, ward_turn = combat.turn_order
    by_id = {row['character_id']: row for row in (enemy, source_turn, ward_turn)}
    combat.turn_order = [by_id[identity] for identity in (caster.id, defender.id, enemy_id)]
    combat.current_turn_index = 0
    combat.turn_states = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, defender.id: {'x': 5, 'y': 5},
        enemy_id: {'x': 9, 'y': 5}}
    await db_session.commit()

    for module in ('spell_rolls', 'ai_turn_spell'):
        monkeypatch.setattr(f'api.combat.{module}.narrate_action', AsyncMock(return_value=None))
    before_choice = (12, 9) if case in {'player_bardic', 'lost_reply', 'sickness_rider'} else (7, 5)
    die = 8 if case == 'sickness_rider' else 10
    combat_server_dice(d20=[2, 17, 10, *before_choice, 19], damage=[3, 3, 4])
    dice = dice_spy(monkeypatch)
    laugh = {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id, 'spell_name': 'Hideous Laughter',
        'spell_level': 1, 'target_ids': [defender.id]}
    await post(client, session, host, 'spell', laugh)
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    assert set(defender.conditions) == {'poisoned', 'prone', 'incapacitated'}

    # Stage a fresh damage action without processing the defender's end-turn save.
    combat.turn_states = {}
    defender.class_resources = {**defender.class_resources,
        'indomitable_remaining': int(case in {'ai_both', 'ready_indomitable'})}
    if case != 'ready_indomitable':
        defender.class_resources = {**defender.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    if case == 'ai_both':
        combat.current_turn_index = 2
        foes = deepcopy(session.game_state['enemies'])
        foes[0].update(level=5, char_class='Wizard', cantrips=['Fire Bolt'], known_spells=['Fire Bolt'])
        session.game_state = {**session.game_state, 'enemies': foes}
        choose = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Fire Bolt',
            'skill_name': 'Fire Bolt', 'target_id': defender.id, 'spell_level': 0, '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', choose)
    elif case == 'ready_indomitable':
        ready_caster = await companion(db_session, session, caster)
        ready_caster.cantrips = ['Fire Bolt']
        ready_caster.level = 5
        ready_caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
        set_character_control(session, ready_caster, user_id=caster.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [defender.id, ready_caster.id]}
        combat.turn_order = [combat.turn_order[0],
            {'character_id': ready_caster.id, 'name': ready_caster.name, 'is_player': False}, *combat.turn_order[1:]]
        combat.current_turn_index = 1
        combat.entity_positions = {**combat.entity_positions, ready_caster.id: {'x': 3, 'y': 5}}
    await db_session.commit()

    if case == 'ai_both':
        endpoint, command, command_owner = 'ai-turn', turn(combat), host
        waiting = await post(client, session, host, endpoint, command)
    elif case == 'ready_indomitable':
        await post(client, session, host, 'ready-action', {'entity_id': ready_caster.id, 'action_type': 'spell',
            'target_id': defender.id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0,
            'expected_turn_token': turn(combat)['expected_turn_token']})
        await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        endpoint, command_owner = 'move', owner
        command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': defender.id, 'to_x': 7, 'to_y': 5}
        parent = await post(client, session, owner, endpoint, command)
        assert parent['pending_movement']
        caster_view = await view(client, session, host)
        ready = caster_view['turn_states'][ready_caster.id]['pending_ready_trigger']
        release = {'combat_id': combat.id, 'character_id': ready_caster.id, 'reaction_type': 'ready_spell',
            'target_id': defender.id, 'pending_reaction_id': ready['pending_reaction_id']}
        waiting = await post(client, session, host, 'reaction', release)
        assert waiting['pending_movement'], waiting
    else:
        endpoint, command_owner = 'spell', host
        command = {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
            'spell_name': 'Ray of Sickness' if case == 'sickness_rider' else 'Fire Bolt',
            'spell_level': int(case == 'sickness_rider'), 'target_ids': [defender.id]}
        prepared = await post(client, session, host, 'spell-roll', command)
        endpoint, command = 'spell-confirm', {'pending_spell_id': prepared['pending_spell_id']}
        waiting = await post(client, session, host, endpoint, command)
    snapshot = await view(client, session, owner)
    defender_turn = snapshot['turn_states'].get(defender.id, {})
    if case == 'zero_damage':
        assert waiting['damage'] == 0 and not waiting.get('pending_after_damage')
        assert BARDIC not in defender_turn and INDOMITABLE not in defender_turn
        await db_session.refresh(defender)
        assert defender.hp_current == 40 and 'incapacitated' in defender.conditions
        assert [row.args[1] for row in dice.call_args_list] == [20,20,20,10,10]
        return
    assert waiting['pending_after_damage'] and waiting.get('reaction_prompt') is None
    key = INDOMITABLE if case == 'ready_indomitable' else BARDIC
    saved = defender_turn[key]
    assert saved['damage_applied'] and saved['applied_damage'] == 6
    assert 'continuation' not in saved
    if key == BARDIC:
        assert 'save_result' not in saved and 'save_dc' not in saved
    assert key not in (await view(client, session, host))['turn_states'].get(defender.id, {})
    answer = {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
        'reaction_type': 'indomitable' if key == INDOMITABLE else 'bardic_spell_save',
        'pending_reaction_id': saved['pending_reaction_id'], **({'indomitable_die': 'other'} if key == INDOMITABLE else {})}
    await post(client, session, host, 'reaction', answer, status=403)
    await post(client, session, owner, 'reaction', {**answer, 'target_id': caster.id}, status=409)
    await db_session.refresh(defender)
    assert defender.hp_current == 34 and 'incapacitated' in defender.conditions
    expected = [20, 20, 20, die, die, 20, 20]
    before = await post(client, session, command_owner, endpoint, command)
    assert before.get('pending_after_damage') or before.get('pending_movement')
    assert [row.args[1] for row in dice.call_args_list] == expected

    if case == 'stale_source':
        # The old effect has ended independently while its save window was open.
        defender.conditions = [condition for condition in defender.conditions if condition != 'incapacitated']
        defender.condition_durations = {key: value for key, value in defender.condition_durations.items() if key != 'incapacitated'}
        await db_session.commit()
    if case == 'lost_reply':
        original = AsyncSession.commit
        async def lose_response(db):
            await original(db)
            raise RuntimeError('single spell save response lost')
        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', lose_response)
            with pytest.raises(RuntimeError, match='single spell save response lost'):
                await post(client, session, owner, 'reaction', answer)

    result = await post(client, session, owner, 'reaction', answer)
    first = result['reaction_effect']['save']
    if key == BARDIC and case != 'stale_source':
        assert first['bardic_inspiration']['roll'] == 4
        expected.append(6)
    if case == 'sickness_rider':
        expected.append(20)
    assert await post(client, session, owner, 'reaction', answer) == result
    if case == 'ai_both':
        pending = result['reaction_prompt']
        assert pending['save_result']['d20'] == 7 and pending['save_result']['total'] == 11
        reroll = {**answer, 'reaction_type': 'indomitable', 'indomitable_die': 'other',
            'pending_reaction_id': pending['pending_reaction_id']}
        result = await post(client, session, owner, 'reaction', reroll)
        expected.append(20)
        earlier = await post(client, session, owner, 'reaction', answer)
        assert not earlier['pending_after_damage'] and earlier['reaction_effect']['save']['bardic_inspiration']['roll'] == 4
    elif key == INDOMITABLE:
        expected.append(20)
    final = await post(client, session, command_owner, endpoint, command)
    assert not final.get('pending_after_damage') and not final.get('pending_movement')
    assert await post(client, session, command_owner, endpoint, command) == final
    if case == 'ready_indomitable':
        settled_release = await post(client, session, host, 'reaction', release)
        assert not settled_release.get('pending_after_damage') and not settled_release.get('pending_movement')
    for actor in (caster, defender, combat):
        await db_session.refresh(actor)
    assert [row.args[1] for row in dice.call_args_list] == expected
    assert defender.hp_current == 34 and set(defender.conditions) == {'poisoned', 'prone'}
    assert caster.spell_slots == {'1st': int(case != 'sickness_rider')}
    if case != 'stale_source':
        assert not caster.concentration
    if key == BARDIC:
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == int(case == 'stale_source')
    assert not get_turn_state(combat, defender.id).get('reaction_used')
