"""Shared spell damage posts every injury before Laughter's repeat saves."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character, GameLog
from services.character_control_service import set_character_control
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
FIREBALL, ACID = 'Fireball', 'Acid Splash'


@pytest.mark.parametrize('case', ['fireball_bardic', 'fireball_npc', 'fireball_automatic', 'fireball_immune',
    'fireball_ai', 'acid_ai', 'acid_ready'])
async def test_shared_damage_keeps_paid_targets_while_laughter_save_waits(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, caster, defender, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, 'release')
    acid, ai = case.startswith('acid'), case.endswith('_ai')
    caster.char_class, caster.level = 'Wizard', 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Hideous Laughter', FIREBALL]
    caster.spell_slots, caster.equipment = {'1st': 2, '3rd': 2}, {'gear': ['Component Pouch']}
    defender.char_class, defender.level, defender.hp_current = 'Fighter', 9, 40
    defender.derived = {**defender.derived, 'hp_max': 40, 'saving_throws': {'wis': 0, 'dex': 0}, 'speed': 30}
    if case == 'fireball_immune':
        defender.derived = {**defender.derived, 'immunities': ['fire']}
    defender.class_resources = {'indomitable_remaining': 0}
    defender.spell_slots, defender.known_spells, defender.prepared_spells = {}, [], []
    actors = {row['character_id']: row for row in combat.turn_order}
    targets = (enemy_id, defender.id) if case == 'fireball_npc' else (defender.id, enemy_id)
    combat.turn_order = [actors[identity] for identity in (caster.id, *targets)]
    combat.current_turn_index, combat.turn_states = 0, {}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, defender.id: {'x': 5, 'y': 5},
        enemy_id: {'x': 6, 'y': 6 if case == 'acid_ready' else 5}}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(hp_current=60, ability_scores={'dex': 10, 'wis': 10, 'int': 10},
        known_spells=[], prepared_spells=[], spell_slots={},
        derived={**enemy['derived'], 'hp_max': 60, 'saving_throws': {'dex': 0, 'wis': 0}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    for module in ('spell_rolls', 'ai_turn_spell'):
        monkeypatch.setattr(f'api.combat.{module}.narrate_action', AsyncMock(return_value=None))

    combat_server_dice(d20=[2])
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': 'Hideous Laughter', 'spell_level': 1,
        'target_ids': [enemy_id if case == 'fireball_npc' else defender.id]})
    for row in (session, defender, combat):
        await db_session.refresh(row)
    if case == 'fireball_npc':
        assert {'prone', 'incapacitated'} <= set(session.game_state['enemies'][0]['conditions'])
    else:
        assert set(defender.conditions) == {'poisoned', 'prone', 'incapacitated'}
    combat.turn_states = {}
    second_id = enemy_id
    if ai:
        second_id = caster.id
        attack_spell = ACID if acid else FIREBALL
        caster.hp_current = 40
        caster.derived = {**caster.derived, 'hp_max': 40}
        enemies = deepcopy(session.game_state['enemies'])
        enemy = enemies[0]
        enemy.update(level=5, char_class='Wizard', known_spells=[attack_spell], prepared_spells=[attack_spell],
            spell_slots={} if acid else {'3rd': 1}, equipment={'gear': ['Component Pouch']},
            derived={**enemy['derived'], 'spell_save_dc': 15})
        session.game_state = {**session.game_state, 'enemies': enemies}
        combat.current_turn_index = 2
        combat.entity_positions = {caster.id: {'x': 6, 'y': 5}, defender.id: {'x': 5, 'y': 5},
            enemy_id: {'x': 10, 'y': 5}}
        selection = {'_acid_targets': [defender.id, second_id]} if acid else {'spell_level': 3}
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': attack_spell, '_planned': True,
            'target_id': defender.id, **selection})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    if case == 'acid_ready':
        holder = await companion(db_session, session, caster)
        holder.char_class, holder.level, holder.cantrips = 'Wizard', 5, [ACID]
        holder.derived = calc_derived('Wizard', 5, holder.ability_scores)
        set_character_control(session, holder, user_id=caster.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [defender.id, holder.id]}
        combat.turn_order = [combat.turn_order[0],
            {'character_id': holder.id, 'name': holder.name, 'is_player': False}, *combat.turn_order[1:]]
        combat.current_turn_index = 1
        combat.entity_positions = {**combat.entity_positions, holder.id: {'x': 3, 'y': 5}}
    uses_bardic = case in {'fireball_bardic', 'fireball_immune'} or ai
    if uses_bardic:
        defender.class_resources = {**defender.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    if case == 'acid_ready':
        defender.class_resources = {**defender.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()

    repeat_rolls = {'fireball_npc': [19, 5], 'fireball_automatic': [19, 5], 'acid_ready': [6, 5, 19],
        'fireball_immune': [], 'fireball_ai': [20, 12, 9]}.get(case, [12, 9])
    damage_dice = 2 if acid else 8
    combat_server_dice(d20=[2, 3, *repeat_rolls], damage=[*([3] * damage_dice), 4])
    dice = dice_spy(monkeypatch)
    if case == 'fireball_npc':
        from services import combat_control_damage_save_service as control, combat_shared_spell_damage_service as shared
        original_roll = control.roll_control_damage_save
        hp_at_npc_save = []

        async def watch_injuries(db, session, actor, damage, **kwargs):
            if isinstance(actor, dict) and actor['id'] == enemy_id:
                hp_at_npc_save.append(((await db.get(Character, defender.id)).hp_current, actor['hp_current']))
            return await original_roll(db, session, actor, damage, **kwargs)

        monkeypatch.setattr(control, 'roll_control_damage_save', watch_injuries)
        monkeypatch.setattr(shared, 'roll_control_damage_save', watch_injuries)

    operator = host
    if ai:
        endpoint, command = 'ai-turn', turn(combat)
        waiting = await post(client, session, operator, endpoint, command)
    elif case == 'acid_ready':
        await post(client, session, host, 'ready-action', {'entity_id': holder.id, 'action_type': 'spell',
            'target_id': defender.id, 'trigger': 'target_moves', 'spell_name': ACID, 'spell_level': 0,
            'expected_turn_token': turn(combat)['expected_turn_token']})
        await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        operator, endpoint = owner, 'move'
        command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': defender.id, 'to_x': 7, 'to_y': 5}
        moved = await post(client, session, operator, endpoint, command)
        assert moved.get('pending_movement')
        trigger = (await view(client, session, host))['turn_states'][holder.id]['pending_ready_trigger']
        release = {'combat_id': combat.id, 'character_id': holder.id, 'reaction_type': 'ready_spell',
            'target_id': defender.id, 'pending_reaction_id': trigger['pending_reaction_id'],
            'ready_spell_target_ids': [defender.id, second_id]}
        waiting = await post(client, session, host, 'reaction', release)
    else:
        declared = await post(client, session, host, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': FIREBALL, 'spell_level': 3, 'target_ids': [], 'aoe_center': '6_5'})
        endpoint, command = 'spell-confirm', {'pending_spell_id': declared['pending_spell_id']}
        waiting = await post(client, session, operator, endpoint, command)

    key = INDOMITABLE if case == 'acid_ready' else BARDIC
    early = (await view(client, session, owner))['turn_states'].get(defender.id, {}).get(key)
    early_choice = None
    if early and not early.get('damage_applied'):
        # Keep the resource through the damage spell's initial Dexterity save.
        early_choice = {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
            'reaction_type': 'decline'}
        id_key = 'pending_spell_id' if early.get('pending_spell_id') else 'pending_reaction_id'
        early_choice[id_key] = early[id_key]
        waiting = await post(client, session, owner, 'reaction', early_choice)

    damage = damage_dice * 3
    expects_choice = case in {'fireball_bardic', 'acid_ready'} or ai
    if expects_choice:
        assert waiting.get('pending_after_damage') or waiting.get('pending_movement'), {
            name: waiting.get(name) for name in ('action', 'pending_save', 'pending_concentration', 'reaction_effect')}
        assert key not in (await view(client, session, host))['turn_states'].get(defender.id, {})
        prompt = (await view(client, session, owner))['turn_states'][defender.id][key]
        assert prompt['damage_applied'] and prompt['applied_damage'] == damage
        assert 'continuation' not in prompt
        choice = {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
            'reaction_type': 'indomitable' if case == 'acid_ready' else 'bardic_spell_save',
            'pending_reaction_id': prompt['pending_reaction_id']}
        before = dice.call_count
        await post(client, session, host, 'reaction', choice, status=403)
        await post(client, session, owner, 'reaction', {**choice, 'target_id': caster.id}, status=409)
        original = await post(client, session, operator, endpoint, command)
        assert original.get('pending_after_damage') or original.get('pending_movement')
        assert dice.call_count == before
        for row in (session, caster, defender):
            await db_session.refresh(row)
        assert defender.hp_current == 40 - damage and 'incapacitated' in defender.conditions
        second_hp = caster.hp_current if ai else session.game_state['enemies'][0]['hp_current']
        assert second_hp == (40 if ai else 60) - damage
        if case == 'fireball_ai':
            assert caster.concentration == '塔莎狂笑术'

        if case == 'fireball_bardic':
            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('shared save response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='shared save response lost'):
                    await post(client, session, owner, 'reaction', choice)
        answer = await post(client, session, owner, 'reaction', choice)
        assert answer == await post(client, session, owner, 'reaction', choice)
        save = answer['reaction_effect']['save']
        if case == 'acid_ready':
            assert save['indomitable']['rolled_result'] == 19
        else:
            assert save['bardic_inspiration']['roll'] == 4

    settled = await post(client, session, operator, endpoint, command)
    assert settled == await post(client, session, operator, endpoint, command)
    assert not settled.get('pending_after_damage') and not settled.get('pending_movement')
    if early_choice:
        declined = await post(client, session, owner, 'reaction', early_choice)
        assert not declined.get('pending_after_damage') and not declined.get('pending_movement')
    if case == 'acid_ready':
        rows = settled['ready_action_results'][0]['target_results']
        released = await post(client, session, host, 'reaction', release)
        assert not released.get('pending_after_damage') and not released.get('pending_movement')
    else:
        rows = settled.get('target_results') or settled['aoe_results']
    assert {row['target_id']: row['damage'] for row in rows} == {
        defender.id: 0 if case == 'fireball_immune' else damage, second_id: damage}
    for row in (defender, caster, combat, session):
        await db_session.refresh(row)
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    saves = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'condition_damage_save']
    assert len(saves) == int(case != 'fireball_immune')
    if saves:
        assert saves[0]['actor_id'] == (enemy_id if case == 'fireball_npc' else defender.id)
        assert saves[0]['save']['ability'] == 'wis' and saves[0]['ended']
        assert saves[0]['damage'] == damage
    assert defender.hp_current == (40 if case == 'fireball_immune' else 40 - damage)
    assert ('incapacitated' in defender.conditions) == (case == 'fireball_immune')
    assert caster.spell_slots == {'1st': 1, '3rd': 2 if acid or ai else 1}
    if case == 'fireball_npc':
        assert hp_at_npc_save == [(16, 36)]
        assert session.game_state['enemies'][0]['conditions'] == ['prone']
    if case == 'fireball_immune':
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == 1
    if ai:
        assert decision.await_count == 1 and caster.concentration is None
        assert session.game_state['enemies'][0]['spell_slots'] == ({} if acid else {'3rd': 0})
    if case == 'acid_ready':
        await db_session.refresh(holder)
        assert not holder.concentration and get_turn_state(combat, holder.id)['reaction_used']
        assert combat.entity_positions[defender.id] == {'x': 7, 'y': 5}
        assert settled['movement_cost'] == 4 and not settled['stood_up']
    assert [call.args[1] for call in dice.call_args_list].count(20) == 2 + len(repeat_rolls)
    assert [call.args[1] for call in dice.call_args_list].count(6) == (
        damage_dice + int(uses_bardic and expects_choice))
