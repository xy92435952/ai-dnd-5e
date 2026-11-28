"""Actual time commands persist each source, including retry and commit faults."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_concentration_effect_service import clear_concentration_sources_from_target
from services.dnd_character_rules import normalize_conditions
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_weapon_bond_endpoints import request_body

pytestmark = pytest.mark.integration


async def stage(db, fixture, *, rounds=10):
    actor, session, headers = fixture
    enemy={'id':'retained-clock-npc','hp_current':20,'conditions':[]}
    for caster, duration in [('older', 700), ('newer', rounds)]:
        _apply_condition_to_character(actor, 'blessed', duration, caster_id=caster,
            spell_name='Bless', spell_level=1, is_concentration=True)
        _apply_condition_to_enemy(enemy,'blessed',duration,caster_id=caster,
            spell_name='Bless',spell_level=1,is_concentration=True)
    session.game_state={**session.game_state,'enemies':[enemy]}
    await db.commit()
    return actor, session, headers


async def observe(client, actor, headers):
    return await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'dex'])


async def check(db, actor, session, remaining):
    await db.refresh(actor); await db.refresh(session)
    assert normalize_conditions(actor.conditions) == ['blessed']
    assert actor.condition_durations['blessed']['duration_rounds'] == remaining
    assert [r['caster_id'] for r in actor.class_resources['condition_sources']['blessed']] == ['older']
    enemy=session.game_state['enemies'][0]
    assert enemy['condition_durations']['blessed']['duration_rounds']==remaining
    assert [r['caster_id'] for r in enemy['condition_sources']['blessed']]==['older']


@pytest.mark.parametrize('legacy_label', [False, True])
async def test_minute_command_parallel_retry_and_reads_do_not_retime(client, db_session, observer, legacy_label):
    actor, session, headers = await stage(db_session, observer)
    if legacy_label:
        actor.conditions = ['祝福']
        enemy = {**session.game_state['enemies'][0], 'conditions': ['祝福']}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        await db_session.commit()
    body = await observe(client, actor, headers)
    url = f'/characters/{actor.id}/know-your-enemy'
    replies = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert [r.status_code for r in replies] == [200, 200]
    assert replies[0].json() == replies[1].json()
    await check(db_session, actor, session, 690)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 1
    saved = deepcopy((actor.class_resources, actor.condition_durations, session.game_state))
    for _ in range(2):
        public = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert public.status_code == 200
        assert 'condition_clock' not in public.text and 'condition_sources' not in public.text
        assert (await client.post(url, headers=headers, json=body)).json() == replies[0].json()
    await db_session.refresh(actor); await db_session.refresh(session)
    assert saved == (actor.class_resources, actor.condition_durations, session.game_state)


@pytest.mark.parametrize('after', [False, True])
async def test_rest_fault_preserves_elapsed_time_and_original_result(client, db_session, observer, monkeypatch, after):
    actor, session, headers = await stage(db_session, observer, rounds=600)
    url = f'/game/sessions/{session.id}/rest?rest_type=short'
    body = {'request_id': str(uuid4())}
    commit = AsyncSession.commit
    async def fail(db):
        if after: await commit(db)
        raise RuntimeError('source clock commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    with pytest.raises(RuntimeError, match='source clock commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.condition_durations['blessed']['duration_rounds'] == (100 if after else 600)
    done = await client.post(url, headers=headers, json=body)
    assert done.status_code == 200, done.text
    await check(db_session, actor, session, 100)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 60
    saved = deepcopy((actor.class_resources, actor.condition_durations, session.game_state))
    assert (await client.post(url, headers=headers, json=body)).json() == done.json()
    await db_session.refresh(actor); await db_session.refresh(session)
    assert saved == (actor.class_resources, actor.condition_durations, session.game_state)
    assert clear_concentration_sources_from_target(actor, caster_id='older') == ['blessed']
    await db_session.commit(); await db_session.refresh(actor)
    assert not actor.conditions and not actor.class_resources.get('condition_sources')
