"""A returned creature's original Laughter source owns each paid injury save."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_feather_fall_176 import (
    END_CONCENTRATION, close_concentration, return_battle, saved, spell_and_end_instructions, target_record,
    upload_env,  # noqa: F401
)
from tests.integration.test_banishment_return_hazards import event, refresh, stage, turn_hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_reaction_moves import battle, maneuver_battle, setup, trip_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_indomitable_hazards import hazard_battle  # noqa: F401
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_displacement_hazard_choices import assign_defender, cast_laughter
from tests.integration.test_laughter_fall_damage_choices import check_landing, choice, inspire, laughed
from tests.integration.test_laughter_single_spell_damage_choices import view

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('current,endpoint', [(True, 'end-turn'), (False, 'delay-turn')])
async def test_return_contact_keeps_environment_and_laughter_saves(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, current, endpoint):
    session, hero, ward, combat, host, _ = turn_hazard_battle
    guest = await assign_defender(db_session, session, hero, ward)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    caster = await cast_laughter(client, db_session, session, combat, hero, ward, host, combat_server_dice,
        position={'x': 3, 'y': 1})
    inspire(ward, caster)
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    _, _, command = await stage(db_session, turn_hazard_battle)
    if not current:
        first, victim, enemy, *others = combat.turn_order
        combat.turn_order = [first, enemy, victim, *others]
        await db_session.commit()
    combat_server_dice(d20=[1, 6, 4, 20], damage=[5, 4])
    dice = dice_spy(monkeypatch)
    started = await post(client, session, host, endpoint, command)
    assert started['pending_save'] and not started.get('pending_after_damage')
    await refresh(db_session, turn_hazard_battle)
    token = turn_token(combat)
    assert ward.hp_current == 60 and 'incapacitated' in ward.conditions
    assert (combat.turn_order[combat.current_turn_index]['character_id'] == ward.id) is current
    decline, prompt = await choice(client, session, combat, guest, ward, 'decline', INDOMITABLE)
    assert prompt['save_result']['ability'] == 'dex'
    paid = await post(client, session, guest, 'reaction', decline)
    assert paid['pending_save'] and paid['pending_after_damage'] and not paid['pending_damage']
    assert paid['turn_start_hazard']['trigger'] == 'banishment_returns'
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and event(combat, ward).get('hazard_result') is None
    waiting = await post(client, session, host, endpoint, command)
    assert waiting['pending_after_damage'] and waiting['pending_save'] and not waiting.get('reaction_prompt')
    save, prompt = await choice(client, session, combat, guest, ward, 'bardic_spell_save', BARDIC)
    assert prompt['applied_damage'] == 5
    assert prompt['pending_reaction_id'] == event(combat, ward)['hazard_wait']
    assert BARDIC not in (await view(client, session, host))['turn_states'].get(ward.id, {})
    await post(client, session, host, 'reaction', save, status=403)
    await post(client, session, guest, 'reaction', {**save, 'target_id': hero.id}, status=409)
    added = await post(client, session, guest, 'reaction', save)
    assert added['pending_save'] and added['pending_after_damage']
    reroll, prompt = await choice(client, session, combat, guest, ward, 'indomitable', INDOMITABLE)
    assert prompt['save_result']['ability'] == 'wis'
    response = await post(client, session, guest, 'reaction', reroll)
    assert not response['pending_save'] and not response['pending_after_damage']
    await refresh(db_session, turn_hazard_battle)
    assert turn_token(combat) == token and 'prone' in ward.conditions and 'incapacitated' not in ward.conditions
    entry = event(combat, ward)
    assert entry['status'] == 'complete' and ward.hp_current == 55
    final = await post(client, session, host, endpoint, command)
    assert final == await post(client, session, host, endpoint, command)
    hazard, = final['turn_start_hazard']['return_hazards']
    assert hazard['saving_throw']['ability'] == 'dex' and hazard['saving_throw']['d20'] == 1
    control = hazard['condition_damage_save']
    assert control['save']['ability'] == 'wis' and control['save']['indomitable']['rolled_result'] == 20 and control['ended']
    old = await post(client, session, guest, 'reaction', decline)
    assert not old['pending_after_damage'] and old['reaction_effect']['hazard']['condition_damage_save'] == control
    assert not (await post(client, session, guest, 'reaction', save))['pending_after_damage']
    assert response == await post(client, session, guest, 'reaction', reroll)
    assert [call.args[1] for call in dice.call_args_list] == [6, 20, 20, 20, 6, 20]


@pytest.mark.parametrize('mode,return_battle', [
    ('decline', 'decline'), ('direct', 'no-caster'), ('protect', 'cast'),
    ('fall_and_ground', 'no-caster'), ('turn', 'turn-start'),
], indirect=['return_battle'])
async def test_return_fall_resumes_original_command(
        client, db_session, return_battle, combat_turn_intent, monkeypatch, mode):
    b = return_battle
    caster = await laughed(client, db_session, b.session, b.combat, b.caster, b.victim, b.host, b.dice,
        monkeypatch, {'x': 2, 'y': 6, 'z': 20})
    if mode == 'fall_and_ground':
        cell = f"{b.origin['x']}_{b.origin['y']}"
        b.combat.grid_data = {**b.combat.grid_data, cell: {
            'type': 'hazard', 'label': 'Fire jet at the landing', 'damage_dice': '1d6', 'damage_type': 'fire'}}
        await db_session.commit()
    end = await spell_and_end_instructions(client, db_session, b)
    endpoint = END_CONCENTRATION.lstrip('/')
    if mode == 'turn':
        b.caster.concentration = None
        endpoint = 'end-turn'
        end = await combat_turn_intent(b.session.id)
    inspire(b.victim, caster)
    await db_session.commit()
    if mode == 'fall_and_ground':
        b.dice[20].extend([6, 4])
        b.dice[6].append(5)
    if mode != 'protect':
        b.dice[20].extend([12, 8])
        b.dice[6].append(4)
    before = list(b.rolls)
    if mode == 'turn':
        initial = await post(client, b.session, b.host, endpoint, end)
        assert initial['pending_damage'] and initial['turn_start_hazard']['trigger'] == 'banishment_returns'
    else:
        await close_concentration(client, b, end)
    feather = None
    if mode not in {'direct', 'fall_and_ground'}:
        feather, choice_prompt = await choice(client, b.session, b.combat, b.guest, b.rescuer,
            'feather_fall' if mode == 'protect' else 'decline', 'pending_attack_reaction')
        assert choice_prompt['trigger'] == 'fall_damage'
        await post(client, b.session, b.guest, 'reaction', feather)
    landing = {**b.origin, 'z': 20 if mode == 'protect' else 0}
    await check_landing(db_session, b.combat, b.victim, landing, 30 if mode == 'protect' else 23)
    if mode != 'protect':
        waiting = await post(client, b.session, b.host, endpoint, end)
        assert waiting['pending_save'] and waiting['pending_after_damage'] and not waiting['pending_damage']
        save, prompt = await choice(client, b.session, b.combat, b.host, b.victim, 'bardic_spell_save', BARDIC)
        assert prompt['applied_damage'] == 7
        assert target_record(b)['return_event']['fall_wait'] == prompt['pending_reaction_id']
        assert BARDIC not in (await view(client, b.session, b.guest))['turn_states'].get(b.victim.id, {})
        await post(client, b.session, b.guest, 'reaction', save, status=403)
        if mode == 'fall_and_ground':
            first_save = {**save, 'reaction_type': 'decline'}
            next_wait = await post(client, b.session, b.host, 'reaction', first_save)
            assert next_wait['pending_after_damage'] and next_wait['pending_save']
            await db_session.refresh(b.combat)
            await db_session.refresh(b.victim)
            assert b.victim.hp_current == 18
            event = target_record(b)['return_event']
            assert not event['fall_result']['condition_damage_save']['ended'] and 'fall_wait' not in event
            save, prompt = await choice(client, b.session, b.combat, b.host, b.victim, 'bardic_spell_save', BARDIC)
            assert prompt['applied_damage'] == 5 and event['hazard_wait'] == save['pending_reaction_id']
            assert save['pending_reaction_id'] != first_save['pending_reaction_id']
        commit = AsyncSession.commit

        async def fail_after_commit(db):
            await commit(db)
            raise RuntimeError('return save response lost')

        if mode == 'decline':
            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', fail_after_commit)
                with pytest.raises(RuntimeError, match='return save response lost'):
                    await post(client, b.session, b.host, 'reaction', save)
        answer = await post(client, b.session, b.host, 'reaction', save)
        assert answer == await post(client, b.session, b.host, 'reaction', save)
        assert answer['reaction_effect']['hazard']['condition_damage_save']['ended']
        assert not answer['pending_save'] and not answer['pending_after_damage']
    state = await saved(db_session, b)
    original = await post(client, b.session, b.host, endpoint, end)
    assert original == await post(client, b.session, b.host, endpoint, end)
    assert not original.get('pending_after_damage') and not original['pending_save']
    assert target_record(b)['return_event']['status'] == 'complete'
    if mode == 'turn':
        hazards = original['turn_start_hazard']['return_hazards']
    else:
        assert original['concentration_ended']
        hazards = original['banishment_return']['hazards']
    hazard = hazards[0]
    if mode == 'protect':
        assert hazard['protected'] and 'condition_damage_save' not in hazard and 'incapacitated' in b.victim.conditions
        assert b.rolls == before
    elif mode == 'fall_and_ground':
        fall, ground = hazards
        assert fall['final_damage'] == 7 and not fall['condition_damage_save']['ended']
        assert ground['final_damage'] == 5 and ground['condition_damage_save']['ended']
        assert 'incapacitated' not in b.victim.conditions
        assert b.rolls == before + [(6, 3), (6, 4), (20, 6), (20, 4), (6, 5), (20, 12), (20, 8), (6, 4)]
        assert not (await post(client, b.session, b.host, 'reaction', first_save))['pending_after_damage']
    else:
        assert hazard['final_damage'] == 7 and hazard['condition_damage_save']['ended']
        assert 'incapacitated' not in b.victim.conditions
        assert b.rolls == before + [(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)]
    if feather:
        earlier = await post(client, b.session, b.guest, 'reaction', feather)
        assert not earlier.get('pending_after_damage') and not earlier['pending_save']
    assert b.caster.spell_slots == {'4th': 1} and b.rescuer.spell_slots == {'1st': 1 if mode == 'protect' else 2}
    assert await saved(db_session, b) == state and not any(b.dice.values())


async def test_broken_ally_concentration_returns_ward_and_resumes_paid_weapon_movement(
        client, db_session, maneuver_battle, combat_server_dice, monkeypatch):
    session, combat, hero, ally, host, _, _ = maneuver_battle
    owner = None

    async def set_up_control(ward):
        nonlocal owner
        owner = await assign_defender(db_session, session, hero, ward)
        monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
        caster = await cast_laughter(client, db_session, session, combat, hero, ward, host, combat_server_dice,
            position={'x': 8, 'y': 8})
        inspire(ward, caster)
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
        await db_session.commit()
        combat_server_dice(d20=[15], damage=[3])

    _, damage, movement, original_damage, ward = await setup(client, db_session, maneuver_battle,
        mode='hazard', before_banishment=set_up_control)
    combat_server_dice(d20=[1, 1, 12, 8], damage=[6, 5, 4])
    dice = dice_spy(monkeypatch)
    first = await post(client, session, host, 'reaction', movement)
    assert first['pending_movement'] and first['pending_save']
    await check_landing(db_session, combat, ward, {'x': 10, 'y': 8}, 60)
    decline, prompt = await choice(client, session, combat, owner, ward, 'decline', INDOMITABLE)
    assert prompt['save_result']['ability'] == 'dex'
    result = await post(client, session, owner, 'reaction', decline)
    assert result['pending_save'] and result['pending_after_damage'] and result['pending_movement']
    await check_landing(db_session, combat, ward, {'x': 10, 'y': 8}, 55)
    assert combat.entity_positions[ally.id] == {'x': 4, 'y': 6}
    await db_session.refresh(ally)
    assert ally.concentration is None and ally.hp_current == 24
    for route, body in [('reaction', movement), ('damage-roll', damage)]:
        replay = await post(client, session, host, route, body)
        assert replay['pending_movement'] and replay['pending_after_damage'] and not replay['reaction_prompt']
    save, prompt = await choice(client, session, combat, owner, ward, 'bardic_spell_save', BARDIC)
    assert prompt['applied_damage'] == 5
    result = await post(client, session, owner, 'reaction', save)
    assert not result['pending_movement'] and not result['pending_after_damage']
    root = await post(client, session, host, 'damage-roll', damage)
    assert root['damage_roll'] == original_damage['damage_roll']
    movement_root = await post(client, session, host, 'reaction', movement)
    assert movement_root['reaction_effect']['to'] == {'x': 3, 'y': 6}
    assert movement_root['reaction_effect']['cost_ft'] == 10
    assert not root['pending_movement'] and not root['pending_after_damage']
    assert result == await post(client, session, owner, 'reaction', save)
    assert [call.args[1] for call in dice.call_args_list] == [6, 20, 6, 20, 20, 20, 6]
