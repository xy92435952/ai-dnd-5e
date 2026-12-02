"""Paid Shove and movement-linked weapon pushes retain landing-triggered Laughter saves."""
from unittest.mock import AsyncMock

import pytest

from services.combat_turn_state_service import get_turn_state
from services.ws_manager import ws_manager
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_fall_damage_choices import check_landing, choice, inspire, laughed
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_reactive_pushing_feather_fall_175 import (
    choice as weapon_choice, pushing_ledge, start_ready, upload_env,  # noqa: F401
)
from tests.integration.test_shove_feather_fall_172 import authored_shove_drop, start_shove  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case,authored_shove_drop', [
    ('direct', 'no_caster'), ('decline', 'third_party'), ('protected', 'third_party'),
], indirect=['authored_shove_drop'])
async def test_shove_keeps_contest_and_updates_landing_receipts(client, db_session, authored_shove_drop, monkeypatch, case):
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, rescuer = authored_shove_drop
    caster = await laughed(client, db_session, session, combat, hero, ward, host, queues,
        monkeypatch, {'x': 3, 'y': 6, 'z': 20})
    inspire(ward, caster)
    if case == 'decline':
        ward.char_class, ward.level = 'Fighter', 9
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    if case != 'protected':
        queues[6].clear()
        queues[6].extend([3, 4, 4])
        queues[20].extend([6, 4, 19] if case == 'decline' else [12, 8])

    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, ward.user_id]))
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    before = list(rolls)
    command, started = await start_shove(client, authored_shove_drop)
    assert started['success'] and started['pending_movement']
    feather = None
    if rescuer:
        feather, prompt = await choice(client, session, combat, host, rescuer,
            'feather_fall' if case == 'protected' else 'decline', 'pending_attack_reaction')
        assert prompt['trigger'] == 'fall_damage'
        started = await post(client, session, host, 'reaction', feather)
    square = {'x': 5, 'y': 7, 'z': 20 if case == 'protected' else 0}
    await check_landing(db_session, combat, ward, square, 30 if case == 'protected' else 23)
    dice = [(20, value) for value in contest]
    if case == 'protected':
        assert not started.get('pending_movement') and not started.get('pending_after_damage')
        visible = (await view(client, session, guest))['turn_states'].get(ward.id, {})
        assert BARDIC not in visible
        assert 'incapacitated' in ward.conditions and ward.class_resources['bardic_inspiration']['uses_remaining'] == 1
    else:
        assert started['pending_movement'] and started['pending_after_damage'] and started['pending_save']
        assert not started['pending_damage'] and not started['pending_concentration']
        frames = {viewer: payload for _, viewer, payload in (call.args for call in sent.await_args_list)
            if payload.get('pending_after_damage')}
        assert set(frames) == {hero.user_id, ward.user_id}
        for viewer, frame in frames.items():
            states = frame['combat']['turn_states']
            assert (BARDIC in states.get(ward.id, {})) == (viewer == ward.user_id)
            assert 'hazard_control_checkpoint' not in str(frame)
        save, prompt = await choice(client, session, combat, guest, ward, 'bardic_spell_save', BARDIC)
        assert prompt['applied_damage'] == 7
        await post(client, session, host, 'reaction', save, status=403)
        await post(client, session, guest, 'reaction', {**save, 'target_id': hero.id}, status=409)
        resolved = await post(client, session, guest, 'reaction', save)
        if case == 'decline':
            assert resolved['pending_after_damage'] and resolved['pending_movement'] and not resolved['pending_concentration']
            save, prompt = await choice(client, session, combat, guest, ward, 'indomitable', INDOMITABLE)
            assert prompt['save_result']['ability'] == 'wis'
            resolved = await post(client, session, guest, 'reaction', save)
            dice.extend([(6, 3), (6, 4), (20, 6), (20, 4), (6, 4), (20, 19)])
        else:
            dice.extend([(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)])
        assert not resolved['pending_movement'] and not resolved['pending_after_damage']
        assert resolved == await post(client, session, guest, 'reaction', save)
    root = await post(client, session, host, 'grapple-shove', command)
    assert root == await post(client, session, host, 'grapple-shove', command)
    assert not root['pending_movement'] and not root['pending_after_damage']
    assert root['attacker_roll']['d20'] == contest[0] and root['target_roll']['d20'] == contest[1]
    if case != 'protected':
        hazard = root['reaction_effect']['hazard']
        assert hazard['final_damage'] == 7 and hazard['condition_damage_save']['ended']
        if feather:
            replay = await post(client, session, host, 'reaction', feather)
            assert replay['reaction_effect']['hazard'] == hazard
        await db_session.refresh(ward)
        assert 'incapacitated' not in ward.conditions
    await db_session.refresh(combat)
    assert get_turn_state(combat, hero.id)['attacks_made'] == 1
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    if rescuer:
        await db_session.refresh(rescuer)
        assert rescuer.spell_slots['1st'] == int(case != 'protected')
    assert rolls == before + dice and not any(queues.values())


@pytest.mark.parametrize('pushing_ledge', ['ready_decline'], indirect=True)
async def test_linked_ready_weapon_preserves_its_move_when_landing_opens_a_save(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch):
    b = pushing_ledge
    caster = await laughed(client, db_session, b.session, b.combat, b.hero, b.ward, b.host, b.queues,
        monkeypatch, {'x': 2, 'y': 7, 'z': 20})
    root, release, hit, ready, declared = await start_ready(client, db_session, b, combat_turn_intent,
        movement_cost=2, attack_dice=(17, 16))
    assert hit['attack_result']['hit'] and hit['attack_result']['disadvantage']
    b.queues[20].extend([2, 6, 4, 12, 8])
    b.queues[10].append(5)
    b.queues[6].extend([3, 4, 4])
    push = weapon_choice(b, b.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    pushed = await post(client, b.session, b.host, 'reaction', push)
    assert pushed['pending_movement']
    await check_landing(db_session, b.combat, b.ward, b.drop, 39)
    inspire(b.ward, caster)
    await db_session.commit()
    before = list(b.rolls)
    feather, prompt = await choice(client, b.session, b.combat, b.guest, b.rescuer, 'decline', 'pending_attack_reaction')
    assert prompt['trigger'] == 'fall_damage'
    waiting = await post(client, b.session, b.guest, 'reaction', feather)
    assert waiting['pending_after_damage'] and waiting['pending_movement'] and waiting['pending_save']
    assert not waiting.get('pending_damage') and not waiting.get('pending_defense')
    await check_landing(db_session, b.combat, b.ward, {**b.drop, 'z': 0}, 32)
    root_wait = await post(client, b.session, b.host, 'move', root)
    assert root_wait['pending_after_damage'] and root_wait['pending_movement'] and root_wait['movement_used'] == 2
    save, prompt = await choice(client, b.session, b.combat, b.host, b.ward, 'bardic_spell_save', BARDIC)
    assert prompt['applied_damage'] == 7
    await post(client, b.session, b.guest, 'reaction', save, status=403)
    done = await post(client, b.session, b.host, 'reaction', save)
    assert not done.get('pending_after_damage') and not done['pending_movement']
    finished = await post(client, b.session, b.host, 'move', root)
    assert finished == await post(client, b.session, b.host, 'move', root)
    attack, = finished['ready_action_results']
    assert attack['attack_result'] == hit['attack_result'] and attack['damage'] == 11
    hazard, = attack['maneuver_effect']['hazards']
    assert hazard['final_damage'] == 7 and hazard['condition_damage_save']['ended']
    assert finished['movement_used'] == 2
    for command, operator in ((release, b.host), (push, b.host), (feather, b.guest), (save, b.host)):
        again = await post(client, b.session, operator, 'reaction', command)
        assert not again.get('pending_after_damage') and not again['pending_movement']
    assert await post(client, b.session, b.host, 'ready-action', ready) == declared
    await db_session.refresh(b.hero)
    await db_session.refresh(b.rescuer)
    assert b.hero.class_resources['superiority_dice_remaining'] == 2
    assert b.hero.equipment['weapons'][0]['ammo'] == 9
    assert b.rescuer.spell_slots == {'1st': 2}
    assert b.rolls == before + [(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)]
    assert not any(b.queues.values())
