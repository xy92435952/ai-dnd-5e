"""Upgrade recoverable old occupancy before its proven encounter roster is lost."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import LEDGER, records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_active_site_review import begin, travel
from tests.integration.test_banishment_reentry_occupancy import start
from tests.integration.test_banishment_site_review import view, body, review
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def legacy(client, db, battle, monkeypatch, dice):
    session, _, _, _ = battle
    key, identity = await begin(client, db, battle, monkeypatch, dice)
    ledger = records(session)
    positions = ledger['casts'][key]['arena']['positions']
    positions['old-visitor'] = positions.pop('world-visitor')
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db.commit()
    return key, identity


async def test_old_paid_cast_retains_identity_before_replacing_roster_and_host_can_review_after_reload(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, hero, _, headers = fighter_battle
    key, identity = await legacy(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    await travel(client, fighter_battle, monkeypatch, 'tower')
    await db_session.refresh(session)
    before = deepcopy(records(session)['casts'][key])
    assert not before['arena']['valid']
    result, request, dm = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    after = records(session)['casts'][key]
    expected = deepcopy(before)
    expected['arena']['positions']['world-visitor'] = expected['arena']['positions'].pop('old-visitor')
    assert after == expected
    assert 'old-visitor' not in records(session)['actors']
    assert (await client.post('/game/action', headers=headers, json=request)).json() == result.json()
    assert dm.await_count == 1
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert 'world-visitor' not in current['entities']
    ended = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': current['combat_id'], 'request_id': 'legacy-site-end'})
    assert ended.status_code == 200, ended.text
    await travel(client, fighter_battle, monkeypatch, 'mine')
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    result = await review(client, fighter_battle, body(snapshot.json()))
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert records(session)['casts'][key]['arena']['valid']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术'
    resumed, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert resumed.status_code == 200, resumed.text
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    ended = await client.post(f'/game/combat/{session.id}/concentration/end', headers=headers, json={
        'combat_id': current['combat_id'], 'character_id': hero.id, 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets']['target']['status'] == 'returned'


@pytest.mark.parametrize('reason', ['missing_clock', 'open_clock', 'different_encounter', 'shared_source', 'ambiguous_actor', 'conflict'])
async def test_unproven_legacy_identity_is_not_merged(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, reason):
    from services.banishment_reentry_occupancy_service import retain_legacy_site_identities
    session, _, _, _ = fighter_battle
    key, _ = await legacy(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    if reason in {'missing_clock', 'open_clock', 'different_encounter'}:
        state = read_gameplay_state(session)
        if reason == 'missing_clock': state.adjudication.combat_clock = None
        elif reason == 'open_clock': state.adjudication.combat_clock.closed = False
        else: state.adjudication.combat_clock.combat_id = 'unrelated-encounter'
        write_gameplay_state(session, state)
    elif reason in {'shared_source', 'ambiguous_actor'}:
        enemies = deepcopy(session.game_state['enemies'])
        visitor = next(actor for actor in enemies if actor['id'] == 'old-visitor')
        enemies.append({**visitor, **({'id': 'another-visitor'} if reason == 'shared_source'
            else {'source_monster_id': 'unrelated-world-id'})})
        session.game_state = {**session.game_state, 'enemies': enemies}
    else:
        ledger = records(session)
        ledger['casts'][key]['arena']['positions']['world-visitor'] = {'x': 8, 'y': 5}
        session.game_state = {**session.game_state, LEDGER: ledger}
    before = deepcopy(session.game_state)
    retain_legacy_site_identities(session)
    assert session.game_state == before


async def test_identity_only_migration_preserves_height_outside_invalidity_and_rolls_back(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    from services.banishment_reentry_occupancy_service import retain_legacy_site_identities
    session, _, _, _ = fighter_battle
    key, _ = await legacy(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    ledger = records(session)
    arena = ledger['casts'][key]['arena']
    arena['positions']['old-visitor'] = {'x': 21, 'y': 5, 'z': 10}
    arena['outside'] = ['old-visitor']
    arena['valid'] = False
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    before = deepcopy(records(session))
    retain_legacy_site_identities(session)
    expected = deepcopy(before)
    arena = expected['casts'][key]['arena']
    arena['positions']['world-visitor'] = arena['positions'].pop('old-visitor')
    arena['outside'] = ['world-visitor']
    assert records(session) == expected
    await db_session.flush()
    await db_session.rollback()
    await db_session.refresh(session)
    assert records(session) == before
    retain_legacy_site_identities(session)
    await db_session.commit()
    await db_session.refresh(session)
    assert records(session) == expected
    state = deepcopy(session.game_state)
    retain_legacy_site_identities(session)
    assert session.game_state == state


async def test_new_encounter_rollback_also_restores_old_identity_and_retry_reapplies_once(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    from sqlalchemy import select
    from models import CombatState
    from services.game_combat_setup_service import init_combat
    from services.character_roster import CharacterRoster
    session, _, _, _ = fighter_battle
    key, _ = await legacy(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    await travel(client, fighter_battle, monkeypatch, 'tower')
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    async def new_encounter():
        await init_combat(session=session, initial_enemies=[{'name': 'Tower guard', 'hp': 100}],
            module=None, characters=await CharacterRoster(db_session, session).party(), db=db_session)
    await new_encounter()
    assert 'world-visitor' in records(session)['casts'][key]['arena']['positions']
    assert session.combat_active
    await db_session.rollback()
    await db_session.refresh(session)
    assert session.game_state == before and not session.combat_active
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    await new_encounter()
    await db_session.commit()
    await db_session.refresh(session)
    arena = records(session)['casts'][key]['arena']
    assert 'old-visitor' not in arena['positions'] and arena['positions']['world-visitor'] == {'x': 7, 'y': 5}
    assert not arena['valid']
