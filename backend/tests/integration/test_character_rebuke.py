"""A readied attacker owns its retaliation save, while the original move waits."""
import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, dice, *, bardic=False, concentration=False, evasion=False, immune=False, subtle=False):
    session, hero, attacker, combat, body, host, guest = fixture
    hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0, 'temporary_hp': 0,
        'armor_of_agathys_active': False}
    hero.known_spells = ['Hellish Rebuke']
    hero.spell_slots = {'1st': 2}
    if subtle:
        hero.char_class, hero.subclass, hero.level = 'Sorcerer', 'Draconic Bloodline', 5
        hero.conditions = ['silenced']
        hero.class_resources = {**hero.class_resources, 'metamagic_known': ['subtle'], 'sorcery_points': 1}
    attacker.concentration = 'Bless' if concentration else None
    if bardic:
        attacker.class_resources = {**attacker.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    if evasion: attacker.char_class, attacker.subclass = 'Rogue', 'Thief'
    if immune: attacker.derived = {**attacker.derived, 'immunities': ['fire']}
    await db.commit()
    dice(d20=[19], damage=[3])
    url = f'/game/combat/{session.id}'
    response = await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first['pending_movement'] and first['reaction_prompt']['options'][0]['type'] == 'hellish_rebuke'
    decision = choice(hero, combat, first['reaction_prompt'], 'hellish_rebuke')
    if subtle:
        options = [item for item in first['reaction_prompt']['options'] if item['type'] == 'hellish_rebuke']
        option, = options
        assert option['metamagic'] == 'subtle'
        decision.update(metamagic='subtle', spell_slot_level=option['spell_slot_level'], target_id=attacker.id)
    return url, first, decision


@pytest.mark.parametrize('mode', ['success', 'subtle_success', 'indomitable', 'decline', 'bardic_success', 'bardic_then_indomitable', 'bardic_decline', 'concentration', 'evasion', 'immune'])
async def test_character_rebuke_chain(client, db_session, cross_ready, combat_server_dice, mode):
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, first, decision = await begin(client, db_session, cross_ready, combat_server_dice,
        bardic=mode.startswith('bardic'), concentration=mode == 'concentration', evasion=mode == 'evasion',
        immune=mode == 'immune', subtle=mode == 'subtle_success')
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
    assert (await client.post(url + '/reaction', headers=host, json={**decision, 'target_id': 'enemy'})).status_code == 409
    saves_without_choice = {'success', 'subtle_success', 'evasion', 'immune'}
    combat_server_dice(d20=[20 if mode in saves_without_choice else 10 if mode == 'bardic_success' else 1], damage=[6, 4])
    rebuke = await client.post(url + '/reaction', headers=host, json=decision)
    assert rebuke.status_code == 200, rebuke.text
    result = rebuke.json()
    await db_session.refresh(hero)
    await db_session.refresh(attacker)
    assert hero.spell_slots['1st'] == 1
    assert (await client.post(url + '/reaction', headers=host, json=decision)).json() == result
    if mode not in saves_without_choice:
        assert result['pending_movement'] and result['reaction_prompt'] is None
        assert attacker.hp_current == 30
        host_view = (await client.get(url, headers=host)).json()
        guest_view = (await client.get(url, headers=guest)).json()
        key = 'pending_reaction_save' if mode.startswith('bardic') else 'pending_indomitable'
        assert key not in host_view['turn_states'][attacker.id]
        prompt = guest_view['turn_states'][attacker.id][key]
        if mode.startswith('bardic'):
            answer = choice(attacker, combat, prompt, 'decline' if mode == 'bardic_decline' else 'bardic_reaction_save')
            assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
            assert (await client.post(url + '/reaction', headers=guest, json={**answer, 'target_id': hero.id})).status_code == 409
            combat_server_dice(d20=[20], damage=[6 if mode == 'bardic_success' else 1])
            answer_response = await client.post(url + '/reaction', headers=guest, json=answer)
            assert answer_response.status_code == 200, answer_response.text
            result = answer_response.json()
            assert (await client.post(url + '/reaction', headers=guest, json=answer)).json() == result
            await db_session.refresh(attacker)
            assert attacker.class_resources['bardic_inspiration']['uses_remaining'] == int(mode == 'bardic_decline')
        if mode != 'bardic_success':
            prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
            answer = choice(attacker, combat, prompt, 'indomitable' if mode in {'indomitable', 'bardic_then_indomitable', 'bardic_decline'} else 'decline')
            assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
            combat_server_dice(d20=[20 if mode in {'indomitable', 'bardic_then_indomitable', 'bardic_decline'} else 1], damage=[1])
            resolved = await client.post(url + '/reaction', headers=guest, json=answer)
            assert resolved.status_code == 200, resolved.text
            result = resolved.json()
            if mode == 'concentration':
                assert result['pending_movement'] and result['pending_save']
                prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
                assert 'continuation' not in prompt
                await db_session.refresh(combat)
                assert combat.turn_states[attacker.id]['pending_indomitable']['continuation']['kind'] == 'concentration'
                combat_server_dice(d20=[20], damage=[1])
                resolved = await client.post(url + '/reaction', headers=guest, json=choice(attacker, combat, prompt, 'indomitable'))
                assert resolved.status_code == 200, resolved.text
                result = resolved.json()
    assert not result['pending_movement']
    await db_session.refresh(attacker)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    damage = 0 if mode in {'evasion', 'immune'} else 10 if mode in {'decline', 'concentration'} else 5
    assert attacker.hp_current == 30 - damage
    assert hero.spell_slots['1st'] == 1
    assert PENDING_MOVE not in combat.turn_states[hero.id]
    assert combat.turn_states[hero.id]['movement_used'] == first['movement_used']
    assert combat.turn_states[attacker.id]['reaction_used']
    original = await client.post(url + '/reaction', headers=host, json=decision)
    assert original.status_code == 200, original.text
    assert original.json()['reaction_effect']['damage_dealt'] == damage
    if mode == 'subtle_success':
        assert original.json()['reaction_effect']['metamagic'] == 'subtle'
        assert hero.class_resources['sorcery_points'] == 0
    assert original.json()['dice_result']['type'] == 'reaction'
    assert original.json()['dice_result']['reaction_type'] == 'hellish_rebuke'
    assert not original.json()['pending_save']
    if mode == 'concentration': assert attacker.concentration == 'Bless'
    assert not (await client.post(url + '/move', headers=host, json=body)).json()['pending_movement']
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 403


async def pause_rebuke(client, db, fixture, dice, *, bardic=False):
    _, hero, attacker, combat, _, host, guest = fixture
    url, _, original = await begin(client, db, fixture, dice, bardic=bardic)
    dice(d20=[1], damage=[6, 4])
    response = await client.post(url + '/reaction', headers=host, json=original)
    assert response.status_code == 200, response.text
    key = 'pending_reaction_save' if bardic else 'pending_indomitable'
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id][key]
    return url, original, choice(attacker, combat, prompt, 'bardic_reaction_save' if bardic else 'indomitable')


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_rebuke_choice_commit_fault(client, db_session, cross_ready, combat_server_dice, monkeypatch, stage):
    from services import state_revision_service
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, original_decision, decision = await pause_rebuke(client, db_session, cross_ready, combat_server_dice)
    original = state_revision_service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit': await original(db, current_session, **kwargs)
        raise RuntimeError('rebuke commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[20], damage=[1])
    with pytest.raises(RuntimeError, match='rebuke commit fault'):
        await client.post(url + '/reaction', headers=guest, json=decision)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(attacker)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 1
    assert attacker.hp_current == (30 if stage == 'before_commit' else 25)
    assert bool(combat.turn_states[hero.id].get(PENDING_MOVE)) == (stage == 'before_commit')
    recovered = await client.post(url + '/reaction', headers=guest, json=decision)
    assert recovered.status_code == 200, recovered.text
    assert not recovered.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).json() == recovered.json()
    await db_session.refresh(attacker)
    assert attacker.hp_current == 25 and attacker.class_resources['indomitable_remaining'] == 0
    original_replay = await client.post(url + '/reaction', headers=host, json=original_decision)
    assert original_replay.status_code == 200 and original_replay.json()['reaction_effect']['damage_dealt'] == 5


@pytest.mark.parametrize('bardic', [False, True])
async def test_rebuke_save_follows_current_controller(client, db_session, cross_ready, combat_server_dice, bardic):
    from services.character_control_service import set_character_control
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, original, decision = await pause_rebuke(client, db_session, cross_ready, combat_server_dice, bardic=bardic)
    await db_session.refresh(session)
    set_character_control(session, attacker, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    response = await client.post(url + '/reaction', headers=host, json=decision)
    assert response.status_code == 200, response.text
    if bardic:
        prompt = (await client.get(url, headers=host)).json()['turn_states'][attacker.id]['pending_indomitable']
        response = await client.post(url + '/reaction', headers=host, json=choice(attacker, combat, prompt, 'indomitable'))
        assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403


@pytest.mark.parametrize('mode', ['resistance', 'temporary_hp', 'downed'])
async def test_rebuke_uses_real_fire_defenses_and_cannot_trigger_armor_retaliation(client, db_session, cross_ready, combat_server_dice, mode):
    _, hero, attacker, combat, _, host, _ = cross_ready
    url, first, decision = await begin(client, db_session, cross_ready, combat_server_dice)
    await db_session.refresh(attacker)
    await db_session.refresh(hero)
    hero_hp = hero.hp_current
    attacker.class_resources = {**attacker.class_resources, 'indomitable_remaining': 0}
    if mode == 'resistance': attacker.derived = {**attacker.derived, 'resistances': ['fire']}
    if mode == 'temporary_hp':
        attacker.class_resources = {**attacker.class_resources, 'temporary_hp': 8, 'temporary_hp_source': 'armor_of_agathys',
            'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    if mode == 'downed': attacker.hp_current = 1
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[6, 4])
    response = await client.post(url + '/reaction', headers=host, json=decision)
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    await db_session.refresh(attacker)
    await db_session.refresh(hero)
    assert attacker.hp_current == {'resistance': 25, 'temporary_hp': 28, 'downed': 0}[mode]
    assert hero.hp_current == hero_hp


async def test_rebuke_bardic_choice_is_private_in_live_dispatch(client, db_session, cross_ready, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    _, hero, attacker, _, _, _, _ = cross_ready
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, attacker.user_id]))
    await pause_rebuke(client, db_session, cross_ready, combat_server_dice, bardic=True)
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert by_user[hero.user_id]['reaction_prompt'] is None
    assert by_user[attacker.user_id]['reaction_prompt']['trigger'] == 'reaction_saving_throw'
    assert 'pending_reaction_save' not in by_user[hero.user_id]['combat']['turn_states'][attacker.id]
    assert 'pending_reaction_save' in by_user[attacker.user_id]['combat']['turn_states'][attacker.id]
    assert PENDING_MOVE not in str(by_user)
