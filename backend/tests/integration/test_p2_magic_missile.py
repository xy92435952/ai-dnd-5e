"""Only new Magic Missile acceptance gaps; old paid Shield recovery stays covered."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.integration.test_magic_missile_shield import missile_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_c208_acid_multi_cutting_words import two_bards, choice as cw_choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('condition', ['caster_blinded', 'target_invisible'])
async def test_new_missile_requires_a_visible_creature_before_any_cost(client, db_session,
        spell_battle, route, condition):
    session, caster, combat, headers, body = spell_battle
    if condition == 'caster_blinded':
        caster.conditions = ['blinded']
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['conditions'] = ['invisible']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision))
    response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
    assert response.status_code == 400 and '看见' in response.json()['detail'], response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision)


@pytest.mark.parametrize('level,count', [(1, 3), (4, 6)])
async def test_v2_cast_rolls_one_shared_die_for_all_individual_darts(client, db_session,
        spell_battle, monkeypatch, level, count):
    session, caster, combat, headers, body = spell_battle
    caster.spell_slots = {'1st': 3, '4th': 2}
    body['spell_level'] = level
    await db_session.commit()
    calls = []

    def one_die(low, high):
        calls.append((low, high))
        assert calls == [(1, 4)]  # No attack/save or second damage die.
        return 2

    monkeypatch.setattr('services.dnd_dice.random.randint', one_die)
    url = f'/game/combat/{session.id}/spell'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == 3 * count
    assert result['dice_detail']['base_roll']['rolls'] == [2]
    assert result['dice_detail']['base_roll']['notation'] == '1d4+1'
    assert [row['damage'] for row in result['dice_detail']['missiles']] == [3] * count
    assert result['target_results'][0]['damage'] == 3 * count
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - 3 * count
    assert caster.spell_slots == ({'1st': 2, '4th': 2} if level == 1 else {'1st': 3, '4th': 1})
    saved = deepcopy((session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision))
    assert (await client.post(url, headers=headers, json=body)).json() == result
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert saved == (session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision)
    assert calls == [(1, 4)]


@pytest.mark.parametrize('reaction', ['shield', 'decline'])
async def test_distribution_shield_precedes_shared_die_and_all_hp(client, db_session,
        missile_battle, monkeypatch, reaction):
    session, caster, combat, headers, body, ward = missile_battle
    body['target_ids'] = [ward.id, 'target', ward.id]
    calls = []
    def die(low, high):
        calls.append((low, high))
        assert calls == [(1, 4)]
        return 3
    monkeypatch.setattr('services.dnd_dice.random.randint', die)
    url, request, waiting = await start(client, missile_battle)
    assert waiting['pending_defense'] and calls == []
    for entity in (session, ward, caster, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == session.game_state['enemies'][0]['hp_current'] == 100
    seq = combat.turn_states[caster.id]['pending_spell']['missile_sequence']
    assert seq['darts'] == body['target_ids'] and seq['phase'] == 'shields'
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], reaction)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    result = done.json()
    assert [r['damage'] for r in result['target_results']] == ([0, 4] if reaction == 'shield' else [8, 4])
    assert [r['damage'] for r in result['dice_detail']['missiles']] == ([0, 4, 0] if reaction == 'shield' else [4, 4, 4])
    for entity in (session, ward, caster, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == (100 if reaction == 'shield' else 92)
    assert session.game_state['enemies'][0]['hp_current'] == 96
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == (2 if reaction == 'shield' else 3)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json()['damage'] == result['damage']
    assert calls == [(1, 4)]


@pytest.mark.parametrize('initial_hp,failures', [(0, 3), (1, 2)])
async def test_each_simultaneous_dart_is_a_separate_zero_hp_event(client, db_session,
        missile_battle, combat_server_dice, initial_hp, failures):
    session, caster, combat, headers, body, ward = missile_battle
    ward.known_spells = []
    ward.hp_current = initial_hp
    ward.death_saves = {'successes': 0, 'failures': 0, 'stable': False}
    await db_session.commit()
    combat_server_dice(damage=[2])
    url, request, done = await start(client, missile_battle)
    assert done['damage'] == 9 and not done.get('pending_save')
    await db_session.refresh(ward)
    assert ward.hp_current == 0 and ward.death_saves['failures'] == failures
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == done
    await db_session.refresh(ward)
    assert ward.death_saves['failures'] == failures


async def test_three_concentration_events_resume_after_all_hp_without_redamage(client, db_session,
        missile_battle, monkeypatch):
    from services.character_control_service import set_character_control
    session, caster, combat, headers, body, ward = missile_battle
    ward.known_spells = []
    ward.char_class, ward.level = 'Fighter', 9
    ward.class_resources = {'indomitable_remaining': 1}
    ward.concentration = 'Bless'
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    dice = iter([3, 1, 20, 20, 20])
    calls = []
    def die(low, high):
        calls.append(high)
        return next(dice)
    monkeypatch.setattr('services.dnd_dice.random.randint', die)
    url, request, waiting = await start(client, missile_battle)
    assert waiting.get('pending_concentration'), waiting
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 88
    seq = combat.turn_states[caster.id]['pending_spell']['missile_sequence']
    assert seq['phase'] == 'aftermath' and len(seq['dart_checkpoints']) == 3
    assert all(cp['application']['target_state']['damage'] == 4 for cp in seq['dart_checkpoints'])
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 0
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    root = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert root.json()['damage'] == 12 and not root.json().get('pending_concentration')
    assert calls == [4, 20, 20, 20, 20]  # One shared d4, three CON, one Indomitable reroll.


async def test_all_darts_land_before_rebuke_can_incapacitate_caster(client, db_session,
        missile_battle, combat_server_dice):
    from services.character_control_service import set_character_control
    session, caster, combat, headers, body, ward = missile_battle
    caster.hp_current = 1
    ward.known_spells = ['Hellish Rebuke']
    set_character_control(session, ward, user_id=caster.user_id)
    body['target_ids'] = [ward.id, 'target', 'target']
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[3])
    url, request, waiting = await start(client, missile_battle)
    assert waiting.get('pending_after_damage'), waiting
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 96 and session.game_state['enemies'][0]['hp_current'] == 92
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    combat_server_dice(d20=[20], damage=[6])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    root = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert [row['damage'] for row in root.json()['target_results']] == [4, 8]
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.hp_current == 0 and session.game_state['enemies'][0]['hp_current'] == 92
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()


async def test_arrival_after_first_dart_keeps_all_original_injuries_and_receipts(client, db_session,
        missile_battle, combat_server_dice):
    from tests.integration.test_banishment_return_spells import setup
    from tests.integration.test_indomitable_hazards import choice as hazard_choice
    session, caster, combat, headers, body, ward = missile_battle
    passenger, url = await setup(db_session, missile_battle)
    body.update(spell_name='魔法飞弹', spell_level=1, target_ids=[ward.id, 'target', 'target'])
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    started = await client.post(url + '/spell', headers=headers, json=body)
    assert started.status_code == 200 and started.json().get('return_spell'), started.text
    for entity in (ward, passenger, session, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 96 and session.game_state['enemies'][0]['hp_current'] == 92
    assert passenger.hp_current == 60
    assert [row['damage'] for row in started.json()['target_results']] == [4, 8]
    assert combat.turn_states[caster.id]['pending_spell']['missile_sequence']['phase'] == 'aftermath'
    public = await client.get(url, headers=headers)
    for private in ('missile_sequence', 'missile_damage', 'missile_pending', 'missile_cast_state', 'magic_missile_plan'):
        assert private not in public.text
    answer = hazard_choice(passenger, combat, started.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[20], damage=[6])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    root = await client.post(url + '/spell', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert [row['damage'] for row in root.json()['target_results']] == [4, 8]
    assert root.json()['dice_detail']['base_roll']['rolls'] == [3]
    for entity in (ward, passenger, session):
        await db_session.refresh(entity)
    assert ward.hp_current == 96 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['hp_current'] == 92
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
@pytest.mark.parametrize('kind', ['enemy', 'companion'])
async def test_ai_original_dart_allocation_uses_one_roll(client, db_session,
        missile_battle, monkeypatch, combat_server_dice, kind):
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    from services.combat_death_save_service import turn_token
    session, caster, combat, headers, _, ward = missile_battle
    ward.known_spells = []
    if kind == 'enemy':
        caster.known_spells = []
        caster.hp_current = 100
        enemy = deepcopy(session.game_state['enemies'][0])
        enemy.update(known_spells=['魔法飞弹'], spell_slots={'1st': 2})
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.turn_order = [combat.turn_order[-1], *combat.turn_order[:-1]]
        targets = [caster.id, ward.id, caster.id]
    else:
        from services.dnd_rules import calc_derived
        caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
        caster.known_spells = ['魔法飞弹']
        caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
        set_character_control(session, caster, user_id=None)
        second = {**deepcopy(session.game_state['enemies'][0]), 'id': 'second', 'name': 'Second target'}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 2, 'y': 1}}
        targets = ['target', 'second', 'target']
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': targets[0], '_missile_targets': targets, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(damage=[3, 1, 1])
    url = f'/game/combat/{session.id}'
    request = {'expected_turn_token': turn_token(combat)}
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert [r['damage'] for r in done.json()['target_results']] == [8, 4], done.text
    assert done.json()['dice_result']['dice']['base_roll']['rolls'] == [3]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert ward.hp_current == (96 if kind == 'enemy' else 100)
    assert (caster.hp_current if kind == 'enemy' else session.game_state['enemies'][0]['hp_current']) == 92
    if kind == 'companion':
        assert session.game_state['enemies'][1]['hp_current'] == 96
    assert (session.game_state['enemies'][0]['spell_slots']['1st'] if kind == 'enemy' else caster.spell_slots['1st']) == (1 if kind == 'enemy' else 2)
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    assert decision.await_count == 1


async def test_ready_dart_allocation_keeps_paid_hold_and_movement_parent(client, db_session,
        missile_battle, combat_server_dice, combat_turn_intent):
    from services.character_control_service import set_character_control
    session, caster, combat, headers, _, ward = missile_battle
    ward.known_spells = []
    ward.char_class, ward.level = 'Fighter', 9
    ward.class_resources = {'indomitable_remaining': 1}
    ward.concentration = 'Bless'
    set_character_control(session, ward, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '魔法飞弹', 'spell_level': 1,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    assert (await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))).status_code == 200
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    moved = await client.post(url + '/move', headers=headers, json=move)
    assert moved.status_code == 200 and moved.json().get('pending_movement'), moved.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['pending_ready_trigger']
    assert prompt['release_targets']['dart_count'] == 3
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': ward.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [ward.id, 'target', ward.id]}
    combat_server_dice(d20=[1, 20, 20], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert waiting.json()['movement_result']['ready_action_results'][0]['pending_concentration']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 92 and session.game_state['enemies'][0]['hp_current'] == 96
    concentration = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': concentration['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_concentration'), done.text
    finished = await client.post(url + '/move', headers=headers, json=move)
    assert finished.status_code == 200 and not finished.json().get('pending_movement'), finished.text
    rows = finished.json()['ready_action_results'][0]['target_results']
    assert [r['damage'] for r in rows] == [8, 4]
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2 and caster.concentration is None
    assert (await client.post(url + '/move', headers=headers, json=move)).json() == finished.json()
    assert not (await client.get(url, headers=headers)).json().get('reaction_pending')


@pytest.mark.parametrize('fault', ['none', 'before_commit', 'after_commit'])
async def test_shared_cutting_words_and_commit_retry_keep_each_dart_once(client, db_session,
        two_bards, combat_server_dice, monkeypatch, fault):
    session, caster, combat, headers, body, targets, owners = two_bards
    body.update(spell_name='魔法飞弹', spell_level=1,
        target_ids=[targets[0].id, targets[1].id, targets[0].id])
    caster.known_spells = ['Magic Missile']
    await db_session.commit()
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/spell', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    first = await cw_choice(client, url, combat, targets[0], owners[0])
    combat_server_dice(damage=[2])
    first_result = await client.post(url + '/reaction', headers=owners[0], json=first)
    assert first_result.status_code == 200 and first_result.json()['pending_defense'], first_result.text
    for target in targets:
        await db_session.refresh(target)
        assert target.hp_current == 100
    second = await cw_choice(client, url, combat, targets[1], owners[1])
    assert (await client.post(url + '/reaction', headers=owners[0], json=second)).status_code == 403
    combat_server_dice(damage=[3])
    if fault != 'none':
        from sqlalchemy.ext.asyncio import AsyncSession
        real_commit = AsyncSession.commit
        async def failing_commit(db):
            if fault == 'after_commit':
                await real_commit(db)
            raise RuntimeError('missile outer transaction fault')
        monkeypatch.setattr(AsyncSession, 'commit', failing_commit)
        with pytest.raises(RuntimeError, match='missile outer transaction fault'):
            await client.post(url + '/reaction', headers=owners[1], json=second)
        monkeypatch.setattr(AsyncSession, 'commit', real_commit)
        for target in targets:
            await db_session.refresh(target)
        assert [t.hp_current for t in targets] == ([100, 100] if fault == 'before_commit' else [98, 99])
        assert targets[1].class_resources['bardic_inspiration_remaining'] == (2 if fault == 'before_commit' else 1)
    done = await client.post(url + '/reaction', headers=owners[1], json=second)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    root = await client.post(url + '/spell', headers=headers, json=body)
    assert [r['damage'] for r in root.json()['target_results']] == [2, 1], root.text
    assert root.json()['dice_detail']['base_roll']['rolls'] == [3]
    assert root.json()['dice_detail']['shared_damage_reduction'] == 3
    assert done.json()['reaction_effect']['cutting_words']['roll'] == 3
    assert done.json()['reaction_effect']['damage_roll_before'] == 2
    assert done.json()['reaction_effect']['damage_roll_after'] == 1
    old = (await client.post(url + '/reaction', headers=owners[0], json=first)).json()
    assert old['reaction_effect']['cutting_words']['roll'] == 2 and old['damage'] == 3
    assert not old['pending_save']
    for target in targets:
        await db_session.refresh(target)
        assert target.class_resources['bardic_inspiration_remaining'] == 1
    assert (await client.post(url + '/reaction', headers=owners[1], json=second)).json() == done.json()


async def test_ai_shield_then_concentration_preserves_original_turn_and_darts(client, db_session,
        missile_battle, monkeypatch, combat_server_dice):
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    from services.combat_death_save_service import turn_token
    session, hero, combat, headers, _, ward = missile_battle
    hero.hp_current, hero.level, hero.subclass = 100, 9, None
    hero.known_spells = []
    hero.concentration = 'Bless'
    hero.class_resources = {'indomitable_remaining': 1}
    hero.derived = {**hero.derived, 'hp_max': 100, 'saving_throws': {'con': 0}, 'subclass_effects': {}}
    set_character_control(session, ward, user_id=hero.user_id)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(known_spells=['魔法飞弹'], spell_slots={'1st': 2})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], *combat.turn_order[:-1]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': ward.id, '_missile_targets': [ward.id, hero.id, hero.id], '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1, 20, 20], damage=[3])
    url, request = f'/game/combat/{session.id}', {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    shield = choice(ward, combat, prompt)
    after_shield = await client.post(url + '/reaction', headers=headers, json=shield)
    assert after_shield.status_code == 200 and after_shield.json()['pending_concentration'], after_shield.text
    assert [r['damage'] for r in after_shield.json()['target_results']] == [0, 8]
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    assert hero.hp_current == 92 and ward.hp_current == 100
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_indomitable']
    answer = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    for entity in (session, combat, hero, ward):
        await db_session.refresh(entity)
    assert hero.hp_current == 92 and hero.concentration == 'Bless'
    assert ward.spell_slots['1st'] == 2 and session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert combat.current_turn_index == 1
    assert decision.await_count == 1
    assert not (await client.post(url + '/reaction', headers=headers, json=shield)).json()['pending_concentration']
    root = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert root.status_code == 200 and root.json()['damage'] == 8 and not root.json()['pending_save'], root.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('entry', ['ordinary', 'ai'])
async def test_initial_counter_second_target_absence_cancels_unformed_paid_darts(client, db_session,
        missile_battle, monkeypatch, entry):
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    from services.combat_death_save_service import turn_token
    session, caster, combat, headers, body, ward = missile_battle
    url = f'/game/combat/{session.id}'
    if entry == 'ordinary':
        reactor = ward
        second = {**deepcopy(session.game_state['enemies'][0]), 'id': 'second', 'name': 'Second'}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 2, 'y': 1}}
        body['target_ids'] = ['target', 'second', 'target']
        route, command = '/spell', body
    else:
        reactor = caster
        caster.hp_current = 100
        ward.known_spells = []
        enemy = deepcopy(session.game_state['enemies'][0])
        enemy.update(known_spells=['魔法飞弹'], spell_slots={'1st': 2})
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.turn_order = [combat.turn_order[-1], *combat.turn_order[:-1]]
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
            'target_id': caster.id, '_missile_targets': [caster.id, ward.id, caster.id], '_planned': True})
        monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
        monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
        route, command = '/ai-turn', {'expected_turn_token': turn_token(combat)}
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 2}
    set_character_control(session, reactor, user_id=caster.user_id)
    await db_session.commit()
    rolls = []
    def die(low, high):
        rolls.append((low, high))
        return 3
    monkeypatch.setattr('services.dnd_dice.random.randint', die)
    waiting = await client.post(url + route, headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert rolls == []
    for entity in (session, combat, caster, ward):
        await db_session.refresh(entity)
    if entry == 'ordinary':
        saved = combat.turn_states[caster.id]['pending_spell']
        assert saved['magic_missile_plan']['dart_target_ids'] == body['target_ids']
        enemies = deepcopy(session.game_state['enemies'])
        enemies[1]['class_resources'] = {'world_presence': {'status': 'departed', 'reason': 'banishment'}}
        session.game_state = {**session.game_state, 'enemies': enemies}
    else:
        saved = combat.turn_states['target']['ai_spell_continuation']['counter_resolution']
        assert saved['magic_missile_plan']['dart_target_ids'] == [caster.id, ward.id, caster.id]
        ward.class_resources = {'world_presence': {'status': 'departed', 'reason': 'banishment'}}
    assert not saved.get('missile_sequence')
    await db_session.commit()
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][reactor.id]['pending_spell_reaction']
    answer = {'character_id': reactor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert done.json()['damage'] == 0 and rolls == [], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    root = await client.post(url + route, headers=headers, json=command)
    assert root.status_code == 200 and root.json()['damage'] == 0, root.text
    for entity in (session, combat, caster, ward):
        await db_session.refresh(entity)
    assert reactor.spell_slots == {'3rd': 2} and not combat.turn_states[reactor.id].get('reaction_used')
    if entry == 'ordinary':
        assert caster.spell_slots['1st'] == 2 and combat.turn_states[caster.id]['action_used']
        assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 100]
    else:
        assert caster.hp_current == ward.hp_current == 100 and combat.current_turn_index == 1
        assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1 and decision.await_count == 1
