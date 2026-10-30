"""Paid reaction attacks expose a saved, private weapon-die choice."""
import asyncio

import pytest

from tests.integration.test_battle_master_riposte import prepare, ai_turn, incoming_battle  # noqa: F401
from tests.integration.test_commanders_strike import begin, cross_ready  # noqa: F401
from tests.integration.test_active_riposte import riposte_battle, active_battle, protection_battle  # noqa: F401
from tests.integration.test_incoming_attack_timing import legendary_battle  # noqa: F401
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


async def offered(client, db, incoming, cross, dice, kind, critical=False, kill=False, origin=False):
    if kind == 'riposte':
        session, actor, combat, headers, decisions = incoming
        await prepare(db, incoming)
        source = actor
        # cross_ready shares incoming_battle and changes its turn for movement.
        combat.current_turn_index = 0
        combat.turn_order = [{'character_id': 'enemy', 'name': 'Enemy', 'is_enemy': True},
            {'character_id': actor.id, 'name': actor.name, 'is_player': True}]
        combat.turn_states = {actor.id: combat.turn_states[actor.id], 'enemy': {}}
        combat.entity_positions = {actor.id: {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'hp_current': 100, 'derived': {'ac': 12, 'hp_max': 100}}]}
    else:
        session, source, actor, combat, decisions, _, headers = cross
        _, command = await begin(client, db, cross, declare=False)
    actor.fighting_style = 'Great Weapon Fighting'
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'magical': origin}]}
    actor.derived = {**calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass,
        fighting_style=actor.fighting_style), 'hp_max': 30, 'ac': 14}
    if kill:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db.commit()
    url = f'/game/combat/{session.id}'
    if kind == 'riposte':
        dice(d20=[1], damage=[3])
        prompt = (await ai_turn(client, incoming))['reaction_prompt']
        command = None
    else:
        declaration = await client.post(url + '/maneuver', headers=cross[-2], json=command)
        assert declaration.status_code == 200, declaration.text
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_commanders_attack']
    request = {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'enemy',
        'reaction_type': 'riposte' if kind == 'riposte' else 'commanders_melee'}
    dice(d20=[20 if critical else 15], damage=[1, 2, 3, 1])
    response = await client.post(url + '/reaction', headers=headers, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['pending_save'] and result['reaction_prompt']['trigger'] == 'weapon_damage_dice'
    return session, source, actor, combat, headers, request, result, command


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('critical', [False, True])
@pytest.mark.parametrize('reroll', [False, True])
async def test_saved_reaction_weapon_subset_continues_once(client, db_session, incoming_battle,
        cross_ready, combat_server_dice, kind, critical, reroll):
    session, source, actor, combat, headers, original, first, declaration = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind, critical)
    url = f'/game/combat/{session.id}'
    prompt = first['reaction_prompt']
    assert [die['value'] for die in prompt['dice']] == ([1, 2, 3, 1] if critical else [1, 2])
    await db_session.refresh(session)
    hp = session.game_state['enemies'][0]['hp_current']
    assert hp == (100 if kind == 'riposte' else 30)
    before = (await client.get(url, headers=headers)).json()
    assert (await client.post(url + '/reaction', headers=headers, json=original)).json() == first
    view = (await client.get(url, headers=headers)).json()
    assert view == before  # A replay cannot commit a new revision or reroll.
    assert view['reaction_pending'] and view['turn_states'][actor.id]['pending_weapon_dice']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert 'pending_commanders_resolution' not in str(view) and 'pending_riposte_resolution' not in str(view)
    selected = {'character_id': actor.id, 'combat_id': combat.id, 'target_id': 'enemy',
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'gwf_reroll' if reroll else 'decline'}
    if reroll:
        selected['gwf_dice'] = [1, 3] if critical else [1]
    combat_server_dice(d20=[1], damage=[6, 1, 4, 5] if reroll else [4, 5])
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=selected) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert not result['pending_save'] and not result['reaction_prompt']
    assert result['weapon_dice_choice']['rolls'] == ([1, 6] if reroll else [1, 2])
    root = (await client.post(url + '/reaction', headers=headers, json=original)).json()
    assert not root['pending_save']
    effect = root['reaction_effect']
    assert effect['attack']['d20'] == (20 if critical else 15) and effect['attack']['hit']
    assert effect['damage_roll']['rolls'] == result['weapon_dice_choice']['rolls']
    assert effect['damage_roll'].get('critical_rolls', []) == ([3, 1] if critical else [])
    await db_session.refresh(source)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == max(0, hp-effect['damage'])
    assert source.class_resources['superiority_dice_remaining'] == (2 if kind == 'riposte' else 3)
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states[actor.id]['attacks_made'] == 2
    assert 'pending_weapon_dice' not in combat.turn_states[actor.id]
    if declaration:
        replay = await client.post(url + '/maneuver', headers=cross_ready[-2], json=declaration)
        assert replay.status_code == 200 and not replay.json()['pending_save']
    else:
        combat_server_dice(d20=[1], damage=[3])
        resumed = await ai_turn(client, incoming_battle)
        assert not resumed.get('reaction_prompt') and incoming_battle[-1].await_count == 1


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
async def test_weapon_choice_kill_finalizes_all_receipts(client, db_session, incoming_battle, cross_ready, combat_server_dice, kind):
    session, source, actor, combat, headers, original, first, declaration = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind, kill=True)
    url = f'/game/combat/{session.id}'
    selected = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
    combat_server_dice(d20=[1], damage=[4])
    result = await client.post(url + '/reaction', headers=headers, json=selected)
    assert result.status_code == 200, result.text
    assert result.json()['combat_over'] and not result.json()['pending_save']
    for request in [selected, original]:
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and replay.json()['combat_over'] and not replay.json()['pending_save'], replay.text
    await db_session.refresh(session)
    assert not session.combat_active and session.game_state['enemies'][0]['hp_current'] == 0
    if declaration:
        result = await client.post(url + '/maneuver', headers=cross_ready[-2], json=declaration)
        assert result.status_code == 200 and result.json()['combat_over'], result.text


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_saved_choice_recovers_commit_failure(client, db_session, incoming_battle, cross_ready, combat_server_dice, monkeypatch, kind, stage):
    from services import combat_commanders_service, combat_riposte_protection_service
    service = combat_riposte_protection_service if kind == 'riposte' else combat_commanders_service
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    url = f'/game/combat/{session.id}'
    selected = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    commit = service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit':
            await commit(db, current_session, **kwargs)
        raise RuntimeError('weapon choice commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fault)
    combat_server_dice(d20=[1], damage=[6, 4])
    with pytest.raises(RuntimeError, match='weapon choice commit fault'):
        await client.post(url + '/reaction', headers=headers, json=selected)
    monkeypatch.setattr(service, 'commit_revisioned', commit)
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['reaction_pending'] == (stage == 'before_commit')
    if stage == 'before_commit':
        prompt = snapshot['turn_states'][actor.id]['pending_weapon_dice']
        assert [die['value'] for die in prompt['dice']] == [1, 2]
    combat_server_dice(d20=[1], damage=[6, 4])
    response = await client.post(url + '/reaction', headers=headers, json=selected)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/reaction', headers=headers, json=selected)).json() == response.json()
    root = (await client.post(url + '/reaction', headers=headers, json=original)).json()
    assert not root['pending_save'] and root['reaction_effect']['attack']['d20'] == 15
    await db_session.refresh(source)
    await db_session.refresh(session)
    assert source.class_resources['superiority_dice_remaining'] == (2 if kind == 'riposte' else 3)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if kind == 'riposte' else 30) - root['reaction_effect']['damage']


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
async def test_private_choice_follows_current_controller_and_rejects_changed_payload(client, db_session,
        incoming_battle, cross_ready, combat_server_dice, monkeypatch, kind):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    from services.character_control_service import set_character_control
    session, host_actor, guest_actor, combat, _, host, guest = cross_ready
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_actor.user_id, guest_actor.user_id]))
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    other_headers, other_user = (guest, guest_actor.user_id) if kind == 'riposte' else (host, host_actor.user_id)
    url = f'/game/combat/{session.id}'
    selected = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    view = (await client.get(url, headers=other_headers)).json()
    assert 'pending_weapon_dice' not in str(view) and 'pending_riposte_resolution' not in str(view) and 'pending_commanders_resolution' not in str(view)
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert by_user[other_user]['reaction_prompt'] is None
    assert by_user[actor.user_id]['reaction_prompt']['trigger'] == 'weapon_damage_dice'
    assert 'pending_riposte_resolution' not in str(by_user) and 'pending_commanders_resolution' not in str(by_user)
    assert (await client.post(url + '/reaction', headers=other_headers, json=selected)).status_code == 403
    for changed in [{'gwf_dice': [0, 0]}, {'gwf_dice': [2]}, {'target_id': 'foreign'}, {'pending_reaction_id': 'old'}]:
        response = await client.post(url + '/reaction', headers=headers, json={**selected, **changed})
        assert response.status_code in {400, 409, 422}, response.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=other_user)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=selected)).status_code == 403
    combat_server_dice(d20=[1], damage=[6, 4])
    result = await client.post(url + '/reaction', headers=other_headers, json=selected)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert (await client.post(url + '/reaction', headers=other_headers, json=selected)).json() == result.json()
    assert (await client.post(url + '/reaction', headers=other_headers, json={**selected, 'gwf_dice': [1]})).status_code == 409
    assert (await client.post(url + '/reaction', headers=headers, json=original)).status_code == 403


@pytest.mark.parametrize('parent,mode', [('move', 'hit'), ('command', 'hit'), ('move', 'both_target_first')])
async def test_protection_weapon_choice_and_concentration_resume_parent(client, db_session, cross_ready, combat_server_dice, parent, mode):
    from tests.integration.test_riposte_protection import prepare as prepare_guard, choice
    session, actor, target, combat, body, host, guest = cross_ready
    url, original, attack, guard = await prepare_guard(client, db_session, cross_ready, combat_server_dice, parent=parent, mode=mode)
    await db_session.refresh(actor)
    actor.fighting_style = 'Great Weapon Fighting'
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    result = await client.post(url + '/reaction', headers=host, json=attack)
    assert result.status_code == 200, result.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    protect = choice(guard, combat, prompt, 'decline')
    combat_server_dice(d20=[15], damage=[1, 2])
    result = await client.post(url + '/reaction', headers=guest, json=protect)
    assert result.status_code == 200 and result.json()['pending_save'], result.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][actor.id]['pending_weapon_dice']
    selected = choice(actor, combat, prompt, 'gwf_reroll')
    selected['gwf_dice'] = [0]
    combat_server_dice(d20=[1, 1], damage=[6, 4])
    result = await client.post(url + '/reaction', headers=host, json=selected)
    assert result.status_code == 200, result.text
    if mode != 'hit':
        assert result.json()['pending_save']
        for owner, headers in [(target, guest), (actor, host)]:
            prompt = (await client.get(url, headers=headers)).json()['turn_states'][owner.id]['pending_indomitable']
            combat_server_dice(d20=[20], damage=[1])
            result = await client.post(url + '/reaction', headers=headers, json=choice(owner, combat, prompt, 'indomitable'))
            assert result.status_code == 200, result.text
    assert not result.json()['pending_save']
    for request, headers in [(attack, host), (protect, guest), (selected, host)]:
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'] and not replay.json().get('awaiting_attack'), replay.text
    if parent == 'move':
        moved = (await client.post(url + '/move', headers=host, json=body)).json()
        assert not moved['pending_movement'] and moved['entity_positions'][actor.id] == {'x': 6, 'y': 5}
    else:
        for suffix, request, headers in [('/maneuver', original['body'], host), ('/reaction', original['attack'], guest)]:
            result = await client.post(url + suffix, headers=headers, json=request)
            assert result.status_code == 200 and not result.json()['pending_save'], result.text


async def test_active_miss_waits_for_riposte_dice_then_target_defense(client, db_session, riposte_battle, combat_server_dice):
    from tests.integration.test_active_riposte import begin as begin_active, choice
    session, _, combat, headers, ward, actor, body = riposte_battle
    ward.fighting_style = 'Great Weapon Fighting'
    ward.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.known_spells, actor.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    url, _, attack = await begin_active(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[10], damage=[1, 2])
    result = await client.post(url + '/reaction', headers=headers, json=attack)
    assert result.status_code == 200 and result.json()['pending_riposte'], result.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_weapon_dice']
    selected = {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': actor.id, 'reaction_type': 'decline'}
    combat_server_dice(d20=[1], damage=[4])
    result = await client.post(url + '/reaction', headers=headers, json=selected)
    assert result.status_code == 200 and result.json()['pending_riposte'], result.text
    await db_session.refresh(actor)
    assert actor.hp_current == 30
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_attack_reaction']
    result = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'shield'))
    assert result.status_code == 200 and not result.json()['pending_riposte'], result.text
    for route, request in [('/reaction', attack), ('/reaction', selected), ('/attack-roll', body)]:
        replay = await client.post(url + route, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    await db_session.refresh(actor)
    assert actor.hp_current == 30 and actor.spell_slots['1st'] == 1


async def test_legendary_miss_waits_for_riposte_weapon_dice(client, db_session, legendary_battle, combat_server_dice, boss_window_intent):
    from tests.integration.test_incoming_attack_timing import react
    session, actor, combat, headers, _ = legendary_battle
    await prepare(db_session, legendary_battle)
    actor.fighting_style = 'Great Weapon Fighting'
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    original = await boss_window_intent(session.id, 'legendary', {'actor_id': 'enemy', 'action_id': 'tail', 'target_id': actor.id}, declare=True)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url + '/legendary-action', headers=headers, json=original)
    assert first.status_code == 200, first.text
    combat_server_dice(d20=[15], damage=[1, 2])
    paused = await react(client, legendary_battle, first.json()['reaction_prompt'], 'riposte')
    assert paused.status_code == 200 and paused.json()['pending_save'], paused.text
    root = await client.post(url + '/legendary-action', headers=headers, json=original)
    assert root.status_code == 200 and root.json()['pending_save'], root.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_weapon_dice']
    combat_server_dice(d20=[1], damage=[4])
    result = await react(client, legendary_battle, prompt, 'decline')
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert (await react(client, legendary_battle, prompt, 'decline')).json() == result.json()
    root = await client.post(url + '/legendary-action', headers=headers, json=original)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
