"""Concentration choices stop later attacks and retain the settled hit."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from api.auth import create_token
from models import CombatState
from services.combat_service import AttackResult

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('defense,choice,fault_stage,held_spell', [
    ('none', 'decline', None, False), ('none', 'indomitable', None, False),
    ('decline', 'decline', None, False), ('decline', 'indomitable', None, False),
    ('shield', 'decline', None, False), ('shield', 'indomitable', None, False),
    ('shield', 'indomitable', 'before_commit', False), ('decline', 'indomitable', 'after_commit', False),
    ('none', 'decline', None, True), ('none', 'indomitable', None, True),
    ('retaliate', 'indomitable', None, False), ('rebuke', 'indomitable', None, False),
])
async def test_concentration_choice_stops_multiattack_then_resumes_once(client, db_session,
        sample_session, sample_character, sample_user, combat_server_dice, monkeypatch, choice, defense, fault_stage, held_spell):
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    from services.dnd_rules import calc_derived
    from services.combat_concentration_effect_service import track_concentration_condition
    session, hero = sample_session, sample_character
    session.combat_active = True
    hero.char_class, hero.level, hero.hp_current = 'Fighter', 9, 50
    hero.derived = calc_derived('Fighter', 9, hero.ability_scores)
    hero.proficient_saves = ['str', 'con']
    hero.class_resources = {'indomitable_remaining': 1}
    concentration = '准备法术: 魔法飞弹' if held_spell else 'Web'
    hero.concentration = concentration
    hero.known_spells = ['Shield'] if defense in {'decline', 'shield'} else ['Hellish Rebuke'] if defense == 'rebuke' else []
    hero.spell_slots = {'1st': 1}
    enemy = {'id': 'enemy-multi', 'name': 'Two attacks', 'hp_current': 100, 'multiattack': 2,
        'derived': {'hp_max': 100, 'ac': 10},
        'actions': [{'name': 'Club', 'type': 'melee_attack', 'damage_dice': '1d6', 'attack_bonus': 10}]}
    expected_hp_after_hit = 46
    if defense == 'retaliate':
        from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
        apply_armor_of_agathys_to_character(hero, spell_level=1)
        enemy['hp_current'] = 1
        expected_hp_after_hit = 50
    trapped = {'id': 'trapped', 'name': 'Trapped target', 'hp_current': 30, 'derived': {'hp_max': 30, 'ac': 10},
        'conditions': ['restrained'], 'condition_durations': {'restrained': 10}}
    if not held_spell:
        track_concentration_condition(trapped, 'restrained', caster_id=hero.id, spell_name='Web', condition_preexisting=False)
    session.game_state = {**session.game_state, 'enemies': [enemy] if defense == 'retaliate' else [enemy, trapped]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True},
            {'character_id': hero.id, 'name': hero.name, 'is_player': True}],
        entity_positions={enemy['id']: {'x': 5, 'y': 5}, hero.id: {'x': 6, 'y': 5}, 'trapped': {'x': 12, 'y': 12}},
        turn_states={})
    if held_spell:
        from services.combat_ready_action_service import build_ready_spell_payload
        combat.turn_states = {hero.id: {'ready_action': build_ready_spell_payload(
            actor_id=hero.id, actor_name=hero.name, target_id=enemy['id'], target_name=enemy['name'],
            spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True, slot_key='1st',
            slots_remaining=0, concentration_spell_name=concentration)}}
    db_session.add(combat)
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'attack', 'action_name': 'Club', 'target_id': hero.id,
        'reason': 'test multiattack concentration', '_planned': True})
    attack = Mock(side_effect=lambda *args, **kwargs: AttackResult(
        attack_roll={'hit': True, 'is_crit': False, 'is_fumble': False, 'attack_total': 30, 'target_ac': 10},
        damage=4, damage_roll={'formula': '1d6', 'rolls': [4], 'total': 4}, narration='hit'))
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr(ai_turn_attack.svc, 'resolve_melee_attack', attack)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['hit']))
    combat_server_dice(d20=[1, 20], damage=[3])
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url, token = f'/game/combat/{session.id}', '1:0:enemy-multi'
    pending = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': token})
    assert pending.status_code == 200, pending.text
    previous_choice = None
    if defense in {'decline', 'shield'}:
        prompt = pending.json()['reaction_prompt']
        previous_choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': defense,
            'target_id': enemy['id'], 'pending_reaction_id': prompt['pending_reaction_id']}
        pending = await client.post(url + '/reaction', headers=headers, json=previous_choice)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    assert pending.json()['reaction_prompt']['trigger'] == 'failed_saving_throw'
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.hp_current == expected_hp_after_hit and hero.concentration == concentration
    assert attack.call_count == 1 and decision.await_count == 1
    assert combat.current_turn_index == 0
    assert combat.turn_states[enemy['id']]['ai_attack_continuation']['attacks_completed'] == 1
    assert (await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': token})).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][hero.id]['pending_indomitable']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id']}
    if fault_stage:
        from services import combat_concentration_decision_service as decisions
        real_commit = decisions.commit_revisioned

        async def fail_commit(db, session, **kwargs):
            if fault_stage == 'after_commit':
                await real_commit(db, session, **kwargs)
            else:
                await db.rollback()
            raise RuntimeError('injected concentration commit failure')

        monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='injected concentration commit failure'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
        await db_session.refresh(hero)
        await db_session.refresh(combat)
        assert hero.hp_current == 46 and combat.current_turn_index == 0
        if fault_stage == 'before_commit':
            assert hero.concentration == concentration and hero.class_resources['indomitable_remaining'] == 1
            assert combat.turn_states[hero.id]['pending_indomitable']['pending_reaction_id'] == answer['pending_reaction_id']
    resolved, replay = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert resolved.status_code == replay.status_code == 200, (resolved.text, replay.text)
    assert resolved.json() == replay.json() and not resolved.json()['pending_save']
    await db_session.refresh(hero)
    if defense == 'retaliate':
        from sqlalchemy import select
        await db_session.refresh(session)
        assert resolved.json()['combat_over'] and resolved.json()['outcome'] == 'victory'
        assert not session.combat_active and hero.hp_current == expected_hp_after_hit
        assert hero.class_resources['indomitable_remaining'] == 0
        assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None
        assert attack.call_count == decision.await_count == 1
        return
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.hp_current == 46
    assert hero.concentration == (concentration if choice == 'indomitable' else None)
    assert hero.class_resources['indomitable_remaining'] == (0 if choice == 'indomitable' else 1)
    assert hero.spell_slots['1st'] == (0 if defense == 'shield' else 1)
    assert bool(combat.turn_states[hero.id].get('reaction_used')) == (defense == 'shield')
    linked = next(e for e in session.game_state['enemies'] if e['id'] == 'trapped')
    assert ('restrained' in linked['conditions']) == (held_spell or choice == 'indomitable')
    if held_spell:
        assert bool(combat.turn_states[hero.id].get('ready_action')) == (choice == 'indomitable')
        if choice == 'decline':
            assert resolved.json()['target_state']['ready_action_failed']['reason'] == 'concentration_lost'
    if previous_choice:
        old = await client.post(url + '/reaction', headers=headers, json=previous_choice)
        assert old.status_code == 200 and not old.json()['pending_save'], old.text
        assert old.json()['target_state']['concentration'] == hero.concentration
    if defense == 'rebuke':
        after = resolved.json()['reaction_prompt']
        assert after['resolution_stage'] == 'after_damage'
        assert after['options'][0]['type'] == 'hellish_rebuke'
        declined = await client.post(url + '/reaction', headers=headers, json={
            'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': after['pending_reaction_id']})
        assert declined.status_code == 200, declined.text
    continued = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': token})
    if defense in {'decline', 'rebuke'}:
        expected_stage = 'before_damage' if defense == 'decline' else 'after_damage'
        assert continued.status_code == 200 and continued.json()['reaction_prompt']['resolution_stage'] == expected_stage, continued.text
        prompt = continued.json()['reaction_prompt']
        # Declining the first hit leaves the reaction available against the second hit.
        second = await client.post(url + '/reaction', headers=headers, json={
            'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': prompt['pending_reaction_id']})
        assert second.status_code == 200, second.text
        continued = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': token})
    assert continued.status_code == 200 and continued.json()['next_turn_index'] == 1, continued.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 42 and combat.current_turn_index == 1
    assert attack.call_count == 2 and decision.await_count == 1

