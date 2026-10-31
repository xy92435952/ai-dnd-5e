"""Exploration trap saves pause before effects and resume through real HTTP."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.state_applicator import StateApplicator
from services.state_apply_result import ApplyResult
from tests.integration.test_exploration_second_wind import fighter  # noqa: F401

pytestmark = pytest.mark.integration


async def trap(db, bundle, dice, *, half=True, fall=False, conditions=None, remaining=1, roll=5, ai=False):
    hero, session, headers = bundle
    hero.hp_current = 50
    hero.class_resources = {'indomitable_remaining': remaining}
    hero.conditions = conditions or []
    if ai:
        set_character_control(session, hero, user_id=None)
    dice(d20=[roll, 18], damage=[3, 4])
    data = {'id': 'saved-trap', 'name': '陷坑' if fall else '毒针', 'save_ability': 'dex', 'save_dc': 15,
        'damage_dice': '2d6', 'damage_type': 'fall' if fall else 'piercing', 'half_on_save': half,
        'conditions_on_fail': ['poisoned'], **({'fall_distance_ft': 30} if fall else {})}
    result = ApplyResult()
    applicator = StateApplicator(db)
    applicator._apply_trap_trigger_delta({'target_id': hero.id, 'trap': data}, {hero.id: hero}, result,
        session, actor_user_id=session.user_id)
    await db.commit()
    return result.exploration_reaction_prompt, data


def command(hero, prompt, kind='indomitable', **extra):
    return {'prompt_id': prompt['id'], 'character_id': hero.id, 'reaction_type': kind, **extra}


@pytest.mark.parametrize('kind,new_roll,half,damage,poisoned', [
    ('decline', 20, True, 7, True), ('indomitable', 18, True, 3, False),
    ('indomitable', 18, False, 0, False), ('indomitable', 1, False, 7, True)])
async def test_saved_trap_optional_choice_concurrent_retry_and_long_rest(client, db_session, fighter,
        combat_server_dice, kind, new_roll, half, damage, poisoned):
    hero, session, headers = fighter
    prompt, _ = await trap(db_session, fighter, combat_server_dice, half=half)
    assert prompt['type'] == 'indomitable'
    await db_session.refresh(hero)
    assert hero.hp_current == 50 and 'poisoned' not in hero.conditions
    url = f'/game/sessions/{session.id}'
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['game_state']['pending_exploration_reaction']['id'] == prompt['id']
    blocked = await client.post(url + '/rest?rest_type=long', headers=headers, json={'request_id': str(uuid4())})
    assert blocked.status_code == 409, blocked.text
    combat_server_dice(d20=[new_roll], damage=[1])
    body = command(hero, prompt, kind)
    replies = await asyncio.gather(*(client.post(url + '/exploration-reaction', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 50 - damage
    assert ('poisoned' in hero.conditions) is poisoned
    assert hero.class_resources['indomitable_remaining'] == (1 if kind == 'decline' else 0)
    assert not session.game_state.get('pending_exploration_reaction')
    assert replies[0].json()['dice_display'][1]['rolls'] == [3, 4]
    rest = await client.post(url + '/rest?rest_type=long', headers=headers, json={'request_id': str(uuid4())})
    assert rest.status_code == 200, rest.text
    await db_session.refresh(hero)
    assert hero.class_resources['indomitable_remaining'] == 1
    after_rest = hero.hp_current
    assert (await client.post(url + '/exploration-reaction', headers=headers, json=body)).json() == replies[0].json()
    await db_session.refresh(hero)
    assert hero.hp_current == after_rest and hero.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('which,damage', [('used', 3), ('other', 7)])
async def test_disadvantage_rerolls_only_selected_d20(client, db_session, fighter, combat_server_dice, which, damage):
    hero, session, headers = fighter
    prompt, _ = await trap(db_session, fighter, combat_server_dice, conditions=['restrained'], roll=1)
    assert prompt['save_result']['d20'] == 1 and prompt['save_result']['other_roll'] == 18
    combat_server_dice(d20=[18], damage=[1])
    body = command(hero, prompt, indomitable_die=which)
    response = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.hp_current == 50 - damage
    effect = response.json()['reaction_effect']
    assert effect['rolls'] == [18] and effect['rerolled_die'] == which
    assert effect['retained_roll'] == (18 if which == 'used' else 1)
    wrong = {**body, 'indomitable_die': 'other' if which == 'used' else 'used'}
    assert (await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=headers, json=wrong)).status_code == 409


@pytest.mark.parametrize('case', ['success', 'empty', 'automatic_failure', 'ai'])
async def test_no_prompt_for_ineligible_or_automatic_saves(db_session, fighter, combat_server_dice, case):
    hero, session, _ = fighter
    prompt, _ = await trap(db_session, fighter, combat_server_dice,
        roll=18 if case == 'success' else 5, remaining=0 if case == 'empty' else 1,
        conditions=['paralyzed'] if case == 'automatic_failure' else [], ai=case == 'ai')
    assert prompt is None
    assert hero.hp_current == (47 if case in {'ai', 'success'} else 43)
    assert hero.class_resources['indomitable_remaining'] == (0 if case in {'ai', 'empty'} else 1)


@pytest.mark.parametrize('after', [False, True])
async def test_exploration_choice_commit_failure_is_recoverable(client, db_session, fighter, combat_server_dice, monkeypatch, after):
    from api.game_routes import exploration_reactions as route
    hero, session, headers = fighter
    prompt, _ = await trap(db_session, fighter, combat_server_dice)
    body = command(hero, prompt)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    original = route.commit_revisioned
    async def fault(db, session, **kwargs):
        if after: await original(db, session, **kwargs)
        raise RuntimeError('exploration choice commit fault')
    combat_server_dice(d20=[18])
    monkeypatch.setattr(route, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='exploration choice commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(route, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert hero.hp_current == (47 if after else 50)
    reply = await client.post(url, headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    await db_session.refresh(hero)
    assert hero.hp_current == 47 and hero.class_resources['indomitable_remaining'] == 0


async def test_choice_transfers_to_current_controller_and_hides_prompt(client, db_session, fighter, combat_server_dice):
    hero, session, headers = fighter
    prompt, _ = await trap(db_session, fighter, combat_server_dice)
    guest = User(id=str(uuid4()), username='exploration-save-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id, role='player')])
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}'
    snap = (await client.get(url, headers=headers)).json()
    assert not snap['game_state'].get('pending_exploration_reaction')
    body = command(hero, prompt)
    assert (await client.post(url + '/exploration-reaction', headers=headers, json=body)).status_code == 403
    for change in [{'prompt_id': 'wrong'}, {'reaction_type': 'feather_fall'}, {'indomitable_die': 'other'}]:
        response = await client.post(url + '/exploration-reaction', headers=guest_headers, json={**body, **change})
        assert response.status_code in {400, 409}, response.text
    combat_server_dice(d20=[18])
    response = await client.post(url + '/exploration-reaction', headers=guest_headers, json=body)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/exploration-reaction', headers=headers, json=body)).status_code == 403


@pytest.mark.parametrize('accept_fall', [False, True])
async def test_indomitable_then_feather_fall_share_one_damage_roll(client, db_session, fighter, combat_server_dice, accept_fall):
    hero, session, headers = fighter
    caster = Character(id=str(uuid4()), session_id=session.id, user_id=session.user_id, is_player=False,
        name='羽落术同伴', race='Human', char_class='Wizard', level=5, ability_scores={'int': 18},
        derived=calc_derived('Wizard', 5, {'int': 18}), hp_current=25, known_spells=['Feather Fall'],
        equipment={'gear': ['Small Feather']},
        prepared_spells=['Feather Fall'], spell_slots={'1st': 2}, class_resources={}, conditions=[])
    db_session.add(caster)
    session.game_state = {**session.game_state, 'companion_ids': [caster.id]}
    set_character_control(session, caster, user_id=session.user_id)
    await db_session.commit()
    prompt, _ = await trap(db_session, fighter, combat_server_dice, fall=True)
    combat_server_dice(d20=[18], damage=[1])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    first = command(hero, prompt)
    response = await client.post(url, headers=headers, json=first)
    assert response.status_code == 200, response.text
    follow = response.json()['exploration_reaction_prompt']
    assert follow['type'] == 'feather_fall' and follow['damage_before'] == 3
    await db_session.refresh(hero)
    assert hero.hp_current == 50
    saved = deepcopy((await client.get(f'/game/sessions/{session.id}', headers=headers)).json())
    assert saved['game_state']['pending_exploration_reaction']['id'] == follow['id']
    second = command(caster, follow, 'feather_fall' if accept_fall else 'decline')
    reply = await client.post(url, headers=headers, json=second)
    assert reply.status_code == 200, reply.text
    await db_session.refresh(hero)
    await db_session.refresh(caster)
    assert hero.hp_current == (50 if accept_fall else 47)
    assert caster.spell_slots['1st'] == (1 if accept_fall else 2)
    assert hero.class_resources['indomitable_remaining'] == 0
    assert reply.json()['dice_display'][1]['rolls'] == [3, 4]
    assert (await client.post(url, headers=headers, json=second)).json() == reply.json()
    old = await client.post(url, headers=headers, json=first)
    assert old.status_code == 200 and old.json()['exploration_reaction_prompt'] is None
