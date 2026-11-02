"""World return commands, saved hazard choices and original-request recovery."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import LEDGER, records, advance_world_banishments
from services.world_banishment_return_service import LEDGER as JOURNAL, journal, return_id
from services.exploration_reaction_service import pending_exploration_reaction
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_continuation import stage
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, character=True, saving=False, reason='hazard', concentrate=False):
    session, hero, _, _ = battle
    key, source, target = await stage(db, battle, native='astral', character=character, remove_enemies=True)
    if character:
        hero.level = 9
        hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 1}
        if concentrate:
            hero.concentration = 'Bless'
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    origin = row['cast']['targets'][target]['origin']
    hazard = {'terrain': 'hazard', 'label': 'Scorched stone', 'damage_dice': '1d6', 'damage_type': 'fire'}
    if saving:
        hazard.update(save_ability='dex', save_dc=15, half_on_save=True)
    if reason == 'unknown':
        row['arena']['valid'] = False
    elif reason == 'full':
        row['arena']['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}
    else:
        row['arena']['grid_data'] = {f'{origin["x"]}_{origin["y"]}': hazard}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await advance_world_banishments(db, session, end_caster_id=source)
    await db.commit()
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'return_pending'
    return key, target, return_id(key, target)


def command(hero, identity):
    return {'request_id': str(uuid4()), 'character_id': hero.id, 'return_id': identity}


async def post(client, battle, body):
    session, _, _, headers = battle
    response = await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize('character', [False, True])
async def test_world_return_places_and_damages_once_without_rest_or_combat(
        client, db_session, fighter_battle, combat_server_dice, character):
    session, hero, _, headers = fighter_battle
    key, target, identity = await prepare(db_session, fighter_battle, character=character)
    before = deepcopy((session.game_state, hero.hp_current, hero.class_resources))
    view = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert view.status_code == 200 and view.json()['entries'][0]['can_resolve'], view.text
    assert view.json()['entries'][0]['status'] == 'waiting'
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert (session.game_state, hero.hp_current, hero.class_resources) == before
    combat_server_dice(damage=[5])
    body = command(hero, identity)
    first = await post(client, fighter_battle, body)
    assert first.json()['status'] == 'completed' and first.json()['damage'] == 5
    await db_session.refresh(session)
    await db_session.refresh(hero)
    after = deepcopy((session.game_state, hero.hp_current, hero.class_resources, session.session_revision))
    assert (await post(client, fighter_battle, body)).json() == first.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert (session.game_state, hero.hp_current, hero.class_resources, session.session_revision) == after
    assert records(session)['casts'][key]['phase'] == 'finished'
    assert world_tick(session) == 0 and not session.combat_active
    if character:
        assert hero.hp_current == before[1] - 5 and 'banishment' not in hero.class_resources
    else:
        assert records(session)['actors'][target]['actor']['hp_current'] == 995
        assert not session.game_state['enemies']
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200 and JOURNAL not in public.text and LEDGER not in public.text


@pytest.mark.parametrize('reason', ['full', 'unknown'])
async def test_waiting_reason_is_durable_and_new_check_can_return_after_geometry_changes(
        client, db_session, fighter_battle, reason):
    session, hero, _, _ = fighter_battle
    key, target, identity = await prepare(db_session, fighter_battle, reason=reason)
    first = await post(client, fighter_battle, command(hero, identity))
    assert first.json()['status'] == 'waiting' and not journal(session)['events']
    await db_session.refresh(session)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena'].update(valid=True, grid_data={})
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    second = await post(client, fighter_battle, command(hero, identity))
    assert second.json()['status'] == 'completed' and second.json()['damage'] is None
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['full_duration'] is False


@pytest.mark.parametrize('accept', [False, True])
async def test_hazard_save_choice_keeps_original_damage_and_recovers_parent(
        client, db_session, fighter_battle, combat_server_dice, accept):
    session, hero, _, headers = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, saving=True)
    hp = hero.hp_current
    combat_server_dice(d20=[1], damage=[5])
    body = command(hero, identity)
    first = await post(client, fighter_battle, body)
    assert first.json()['status'] == 'awaiting_choice'
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.hp_current == hp
    pending = pending_exploration_reaction(session)
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert '_world_banishment_return' not in public.text
    child = {'prompt_id': pending['id'], 'character_id': hero.id,
        'reaction_type': 'indomitable' if accept else 'decline'}
    combat_server_dice(d20=[20], damage=[99])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    result = await client.post(url, headers=headers, json=child)
    assert result.status_code == 200 and not result.json()['exploration_reaction_prompt'], result.text
    assert (await client.post(url, headers=headers, json=child)).json() == result.json()
    parent = await post(client, fighter_battle, body)
    assert parent.json()['status'] == 'completed' and parent.json()['damage'] == (2 if accept else 5)
    await db_session.refresh(hero)
    assert hero.hp_current == hp - (2 if accept else 5)
    assert hero.class_resources['indomitable_remaining'] == (0 if accept else 1)


async def test_after_damage_concentration_choice_does_not_repeat_damage(
        client, db_session, fighter_battle, combat_server_dice):
    session, hero, _, headers = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, concentrate=True)
    hp = hero.hp_current
    combat_server_dice(d20=[1], damage=[5])
    body = command(hero, identity)
    first = await post(client, fighter_battle, body)
    assert first.json()['status'] == 'awaiting_choice'
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.hp_current == hp - 5
    pending = pending_exploration_reaction(session)
    assert pending['save_kind'] == 'concentration'
    child = {'prompt_id': pending['id'], 'character_id': hero.id, 'reaction_type': 'decline'}
    result = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=headers, json=child)
    assert result.status_code == 200, result.text
    assert (await post(client, fighter_battle, body)).json()['status'] == 'completed'
    await db_session.refresh(hero)
    assert hero.hp_current == hp - 5 and hero.concentration is None


@pytest.mark.parametrize('after_commit', [False, True])
async def test_child_commit_fault_recovers_original_save_and_damage(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, after_commit):
    from services import world_banishment_return_reaction as reactions
    session, hero, _, headers = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, saving=True)
    hp = hero.hp_current
    combat_server_dice(d20=[1], damage=[5])
    body = command(hero, identity)
    await post(client, fighter_battle, body)
    await db_session.refresh(session)
    pending = pending_exploration_reaction(session)
    child = {'prompt_id': pending['id'], 'character_id': hero.id, 'reaction_type': 'indomitable'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    original = reactions.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('world child commit interrupted')
    monkeypatch.setattr(reactions, 'commit_revisioned', fault)
    combat_server_dice(d20=[20], damage=[99])
    with pytest.raises(RuntimeError, match='world child commit interrupted'):
        await client.post(url, headers=headers, json=child)
    monkeypatch.setattr(reactions, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert hero.hp_current == hp - (2 if after_commit else 0)
    assert hero.class_resources['indomitable_remaining'] == (0 if after_commit else 1)
    combat_server_dice(d20=[20], damage=[99])
    result = await client.post(url, headers=headers, json=child)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=headers, json=child)).json() == result.json()
    assert (await post(client, fighter_battle, body)).json()['damage'] == 2
    await db_session.refresh(hero)
    assert hero.hp_current == hp - 2 and hero.class_resources['indomitable_remaining'] == 0


async def test_pending_choice_blocks_new_encounter_and_changed_command(
        client, db_session, fighter_battle, combat_server_dice):
    from fastapi import HTTPException
    from services.game_combat_setup_service import init_combat
    from services.adjudication_service import assert_no_pending_adjudication
    session, hero, _, headers = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, saving=True)
    combat_server_dice(d20=[1], damage=[5])
    body = command(hero, identity)
    await post(client, fighter_battle, body)
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        await init_combat(session=session, initial_enemies=[], characters=[hero], module=None, db=db_session)
    assert error.value.status_code == 409
    with pytest.raises(HTTPException):
        assert_no_pending_adjudication(session)
    assert session.game_state == before
    view = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert view.json()['entries'][0]['status'] == 'resolving'
    assert not view.json()['entries'][0]['can_resolve']
    blocked = await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers, json=command(hero, identity))
    assert blocked.status_code == 409
    assert (await post(client, fighter_battle, body)).json()['status'] == 'awaiting_choice'


async def test_current_controller_can_finish_after_handoff_old_controller_cannot_replay(
        client, db_session, fighter_battle, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, _, headers = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, saving=True)
    guest = User(id=str(uuid4()), username='return-guest', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer = True
    session.host_user_id = session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/banishment-returns'
    body = command(hero, identity)
    denied = await client.post(url, headers=guest_headers, json=body)
    assert denied.status_code == 403
    combat_server_dice(d20=[1], damage=[5])
    await post(client, fighter_battle, body)
    await db_session.refresh(session)
    pending = pending_exploration_reaction(session)
    child = {'prompt_id': pending['id'], 'character_id': hero.id, 'reaction_type': 'decline'}
    child_url = f'/game/sessions/{session.id}/exploration-reaction'
    assert (await client.post(child_url, headers=guest_headers, json=child)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(child_url, headers=headers, json=child)).status_code == 403
    result = await client.post(child_url, headers=guest_headers, json=child)
    assert result.status_code == 200, result.text
    assert (await client.post(child_url, headers=guest_headers, json=child)).json() == result.json()
    assert (await client.post(child_url, headers=headers, json=child)).status_code == 403
    assert (await client.post(url, headers=guest_headers, json=body)).json()['status'] == 'completed'


async def test_ai_return_uses_saved_hazard_and_automatic_indomitable(
        client, db_session, fighter_battle, combat_server_dice):
    from services.character_control_service import set_character_control
    session, hero, _, _ = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle, saving=True)
    hp = hero.hp_current
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[1, 20], damage=[5])
    first = await post(client, fighter_battle, command(hero, identity))
    assert first.json()['status'] == 'completed' and first.json()['damage'] == 2
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == hp - 2 and hero.class_resources['indomitable_remaining'] == 0
    assert pending_exploration_reaction(session) is None


@pytest.mark.parametrize('after_commit', [False, True])
async def test_root_commit_fault_and_original_request_do_not_duplicate_hazard(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, after_commit):
    from api.game_routes import banishment_returns
    session, hero, _, _ = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle)
    hp = hero.hp_current
    original = banishment_returns.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('world return commit interrupted')
    monkeypatch.setattr(banishment_returns, 'commit_revisioned', fault)
    combat_server_dice(damage=[5])
    body = command(hero, identity)
    with pytest.raises(RuntimeError, match='world return commit interrupted'):
        await post(client, fighter_battle, body)
    monkeypatch.setattr(banishment_returns, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert hero.hp_current == hp - (5 if after_commit else 0)
    combat_server_dice(damage=[5])
    assert (await post(client, fighter_battle, body)).json()['status'] == 'completed'
    await db_session.refresh(hero)
    assert hero.hp_current == hp - 5
