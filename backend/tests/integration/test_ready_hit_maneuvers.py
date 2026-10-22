"""Ready hit confirmation, maneuvers and human saves resume the same movement."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_movement_precision_service import FRAME, PROMPT
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_ready_postroll_precision import prepare, trigger
from tests.integration.test_ready_postroll_precision import maneuver_battle, pushing_battle, trip_battle, battle, spell_battle, shield_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice

pytestmark = pytest.mark.integration


async def stage(client, db, fixture, dice, name, *, ranged=False, shield=False, roll=17, resources=None):
    session, hero, combat, _, _ = fixture
    actor, move, url, headers = await prepare(client, db, fixture, ranged=ranged)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    hero.known_spells, hero.prepared_spells, hero.spell_slots = [], [], {}
    if shield:
        hero.subclass = 'Eldritch Knight'
        hero.known_spells, hero.prepared_spells, hero.spell_slots = ['Shield'], ['Shield'], {'1st': 1}
    hero.class_resources = {'indomitable_remaining': 0, **(resources or {})}
    if name == 'disarm':
        hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    await db.commit()
    dice(d20=[roll], damage=[3, 3])
    waiting, release = await trigger(client, url, headers, actor, combat, move)
    assert waiting['pending_movement'], waiting
    return session, hero, actor, combat, headers, url, move, release, waiting['reaction_prompt']


def maneuver_choice(actor, combat, prompt):
    option = prompt['options'][0]
    command = choice(actor, combat, prompt, option['type'])
    if option.get('maneuver_item_key'):
        command['maneuver_item_key'] = option['maneuver_item_key']
    return command


@pytest.mark.parametrize('ranged', [False, True])
@pytest.mark.parametrize('name,condition', [('trip', 'prone'), ('goading', 'goaded'), ('menacing', 'frightened'),
    ('distracting', 'distracted'), ('disarm', None)])
async def test_ready_hit_maneuver_uses_saved_damage_and_one_reaction(client, db_session, incoming_battle,
        combat_server_dice, name, condition, ranged):
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, name, ranged=ranged)
    assert prompt['maneuver_stage'] == 'hit' and prompt['attack_source'] == 'ready'
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == 50 and actor.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[actor.id]['reaction_used'] and not combat.turn_states[actor.id].get('attacks_made')
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot) and snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    command = maneuver_choice(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert not result['pending_movement']
    ready = result['movement_result']['ready_action_results']
    assert len(ready) == 1 and ready[0]['damage'] == 11 and ready[0]['attack_result'] == prompt['attack_result']
    assert ready[0]['maneuver_damage']['total'] == 5
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.hp_current == 39 and actor.class_resources['superiority_dice_remaining'] == 2
    assert FRAME not in combat.turn_states[actor.id] and 'ready_action' not in combat.turn_states[actor.id]
    assert combat.entity_positions[hero.id] == {'x': 6, 'y': 5} and combat.turn_states[hero.id]['movement_used'] == 1
    if condition:
        assert condition in hero.conditions
    else:
        assert len(session.game_state['ground_items']) == 1 and not hero.equipment['weapons']
    if ranged:
        assert not actor.equipment['weapons']
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', command)):
        replay = await client.post(url + path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('mode', ['blocked', 'still_hit', 'decline'])
async def test_shield_confirms_hit_before_any_maneuver_cost(client, db_session, incoming_battle, combat_server_dice, mode):
    _, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=20 if mode == 'still_hit' else 14)
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    assert all(opt['type'] == 'shield' for opt in prompt['options'])
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    defense = choice(hero, combat, prompt, 'decline' if mode == 'decline' else 'shield')
    response = await client.post(url + '/reaction', headers=headers, json=defense)
    assert response.status_code == 200, response.text
    if mode == 'blocked':
        assert not response.json()['pending_movement']
        ready = response.json()['movement_result']['ready_action_results'][0]
        assert not ready['attack_result']['hit'] and ready['damage'] == 0
    else:
        hit = response.json()['reaction_prompt']
        assert hit['maneuver_stage'] == 'hit' and hit['reactor_character_id'] == actor.id
        await db_session.refresh(hero)
        assert hero.hp_current == 50
        combat_server_dice(d20=[1], damage=[5, 5])
        response = await client.post(url + '/reaction', headers=headers, json=maneuver_choice(actor, combat, hit))
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == (50 if mode == 'blocked' else 31 if mode == 'still_hit' else 39)
    assert actor.class_resources['superiority_dice_remaining'] == (3 if mode == 'blocked' else 2)
    assert hero.spell_slots['1st'] == (1 if mode == 'decline' else 0)
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', defense)):
        replay = await client.post(url + path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('bardic', [False, True])
@pytest.mark.parametrize('reroll', [False, True])
async def test_target_save_choices_keep_the_original_hit_waiting(client, db_session, incoming_battle,
        combat_server_dice, bardic, reroll):
    resources = {'indomitable_remaining': 1}
    if bardic:
        resources['bardic_inspiration'] = {'die': 'd6', 'uses_remaining': 1, 'source_id': 'bard'}
    _, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', resources=resources)
    combat_server_dice(d20=[1], damage=[5])
    command = maneuver_choice(actor, combat, prompt)
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    save_prompt = response.json()['reaction_prompt']
    if bardic:
        assert save_prompt['trigger'] == 'maneuver_saving_throw'
        response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, save_prompt, 'decline'))
        assert response.status_code == 200, response.text
        save_prompt = response.json()['reaction_prompt']
    assert save_prompt['trigger'] == 'failed_saving_throw'
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 50 and 'prone' not in hero.conditions and actor.class_resources['superiority_dice_remaining'] == 2
    combat_server_dice(d20=[20], damage=[1])
    answer = choice(hero, combat, save_prompt, 'indomitable' if reroll else 'decline')
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    assert hero.hp_current == 39 and ('prone' in hero.conditions) is not reroll
    assert hero.class_resources['indomitable_remaining'] == (0 if reroll else 1)
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', answer)):
        replay = await client.post(url + path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('kind', ['parry', 'decline'])
async def test_damage_defense_follows_maneuver_and_includes_its_damage(client, db_session, incoming_battle,
        combat_server_dice, kind):
    _, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', resources={'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2})
    combat_server_dice(d20=[1], damage=[5])
    command = maneuver_choice(actor, combat, prompt)
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    defense = response.json()['reaction_prompt']
    assert defense['resolution_stage'] == 'before_damage'
    assert any(opt['type'] == 'parry' for opt in defense['options'])
    await db_session.refresh(hero)
    assert hero.hp_current == 50 and 'prone' not in hero.conditions
    combat_server_dice(d20=[20], damage=[3])
    answer = choice(hero, combat, defense, kind)
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    ready = response.json()['movement_result']['ready_action_results'][0]
    assert ready['raw_damage'] == 11 and ready['maneuver_damage']['total'] == 5
    assert ready['maneuver_effect']['condition'] == 'prone'
    assert (ready['damage'] < 11) is (kind == 'parry')
    await db_session.refresh(hero)
    assert hero.hp_current == 50 - ready['damage'] and 'prone' in hero.conditions
    assert hero.class_resources['superiority_dice_remaining'] == (1 if kind == 'parry' else 2)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == response.json()


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('phase', ['hit', 'shield', 'save'])
async def test_each_choice_commits_once_with_its_movement_parent(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after_commit, phase):
    from services import state_revision_service
    session, hero, actor, combat, headers, url, _, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'disarm' if phase == 'hit' else 'trip',
        shield=phase == 'shield', roll=14,
        resources={'indomitable_remaining': 1} if phase == 'save' else None)
    command = choice(hero, combat, prompt, 'shield') if phase == 'shield' else maneuver_choice(actor, combat, prompt)
    if phase == 'save':
        combat_server_dice(d20=[1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=command)
        assert response.status_code == 200 and response.json()['pending_save'], response.text
        command = choice(hero, combat, response.json()['reaction_prompt'], 'indomitable')
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ready hit choice response lost')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[20 if phase == 'save' else 1], damage=[5])
    with pytest.raises(RuntimeError, match='ready hit choice response lost'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    hp = 50 if phase == 'shield' else 39
    assert hero.hp_current == (hp if after_commit else 50)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if phase == 'save' or phase == 'hit' and after_commit else 3)
    if phase == 'shield':
        assert hero.spell_slots['1st'] == (0 if after_commit else 1)
    if phase == 'save':
        assert hero.class_resources['indomitable_remaining'] == (0 if after_commit else 1)
    combat_server_dice(d20=[20 if phase == 'save' else 1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == hp
    if phase == 'hit':
        assert len(session.game_state['ground_items']) == 1
    assert not (await client.post(url + '/reaction', headers=headers, json=release)).json()['pending_movement']


async def test_attacker_and_defender_keep_independent_private_choices(client, db_session, incoming_battle, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, actor, combat, host, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', resources={'indomitable_remaining': 1})
    guest = User(id=str(uuid4()), username='ready-hit-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(actor)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    command = maneuver_choice(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    assert PROMPT not in str((await client.get(url, headers=host)).json())
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=auth, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    assert response.json()['reaction_prompt'] is None
    host_view = (await client.get(url, headers=host)).json()
    save_prompt = host_view['turn_states'][hero.id]['pending_indomitable']
    assert FRAME not in str(host_view)
    guest_view = (await client.get(url, headers=auth)).json()
    assert 'pending_indomitable' not in str(guest_view) and FRAME not in str(guest_view)
    answer = choice(hero, combat, save_prompt, 'decline')
    assert (await client.post(url + '/reaction', headers=auth, json=answer)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(hero)
    assert hero.hp_current == 39 and 'prone' in hero.conditions
    assert not (await client.post(url + '/reaction', headers=auth, json=command)).json()['pending_movement']


async def finish_hit_chain(client, db, url, headers, combat, actor, response, dice):
    from models import Character
    release = choice(actor, combat, response.json()['reaction_prompt'])
    dice(d20=[17], damage=[3, 3])
    response = await client.post(url + '/reaction', headers=headers, json=release)
    commands, hit_seen, save_seen = [release], False, False
    for _ in range(8):
        assert response.status_code == 200, response.text
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            break
        reactor = await db.get(Character, prompt['reactor_character_id'])
        if prompt.get('maneuver_stage') == 'hit':
            command = maneuver_choice(actor, combat, prompt)
            hit_seen = True
        else:
            command = choice(reactor, combat, prompt, 'decline')
            save_seen |= prompt.get('trigger') == 'failed_saving_throw'
        dice(d20=[1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=command)
        commands.append(command)
    assert hit_seen and not response.json().get('pending_movement'), response.text
    for command in commands:
        replay = await client.post(url + '/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    return response.json(), save_seen


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
async def test_hit_save_returns_through_nested_ready_movement(client, db_session, maneuver_battle, combat_server_dice, root_kind):
    from services.character_control_service import set_character_control
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, _, _, _ = await setup_chain(client, db_session, maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['trip']}
    ward.char_class, ward.level = 'Fighter', 9
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    set_character_control(session, ward, user_id=session.user_id)
    await db_session.commit()
    first = await client.post(url + endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    _, save_seen = await finish_hit_chain(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    assert save_seen
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and 'prone' in ward.conditions
    assert not any(s.get('pending_movement_continuation') or s.get(FRAME) for s in combat.turn_states.values())
    replay = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not replay.get('pending_movement') and FRAME not in str(replay)


async def test_hit_save_returns_to_original_pushing_damage(client, db_session, pushing_battle, combat_server_dice):
    from services.character_control_service import set_character_control
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward):
        await db_session.refresh(entity)
    combat.grid_data = {}
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['trip']}
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    set_character_control(session, ward, user_id=session.user_id)
    await db_session.commit()
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    await finish_hit_chain(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft'] == 15
    assert final['damage_roll'] == first.json()['damage_roll'] and final['total_damage'] == first.json()['total_damage']


@pytest.mark.parametrize('name', ['trip', 'goading', 'menacing', 'distracting', 'disarm'])
async def test_ready_maneuver_on_enemy_keeps_original_ai_decision(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, name):
    from tests.integration.test_ai_enemy_movement import setup_enemy_move
    from tests.integration.test_opportunity_precision import make_master
    from services.combat_ready_action_service import build_ready_attack_payload
    session, actor, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch, 'dash', ready=False)
    make_master(session, actor)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['ac'] = 20
    enemies[0]['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, actor.id: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=actor.id, actor_name=actor.name, target_id='target', target_name='Moving monster')}}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    await finish_hit_chain(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    await db_session.refresh(session)
    if name != 'disarm':
        assert {'trip': 'prone', 'goading': 'goaded', 'menacing': 'frightened', 'distracting': 'distracted'}[name] in session.game_state['enemies'][0]['conditions']
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 0, done.text
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 89 and actor.class_resources['superiority_dice_remaining'] == 2
    if name == 'disarm':
        assert len(session.game_state['ground_items']) == 1
