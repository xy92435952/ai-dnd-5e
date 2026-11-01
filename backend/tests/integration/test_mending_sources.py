"""One learning grant survives HTTP, persistence, AI and uncertain responses."""
import asyncio
from copy import deepcopy
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.mending_source_service import resolve_source, source_options
from services.long_casting_clock_service import enter_combat_clock
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_executor import equip, broken, world_tick
from tests.integration.test_mending_metamagic import finish
from tests.integration.test_exploration_counterspell import pair, response_choice  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_ai_long_casting import ai, mock_enemy_turn
from tests.integration.test_long_casting_handoff import control, reload

pytestmark = pytest.mark.integration
TARGET = {'item_id': 'key-1', 'break_id': 'split'}


def dual(c, cls='Cleric', origin='Wizard'):
    c.char_class = cls
    c.feats = [{'name': 'Magic Initiate', 'spellcasting_class': origin,
        'cantrips': ['Mending', 'Light'], 'spell': 'Magic Missile'}]


async def begin(client, s, c, h, source=None, **extra):
    state = await view(client, s, c, h, f'?learning_source={source}' if source else '')
    req = body(c, state, spell_name='Mending', target=TARGET, **extra)
    if source is not None:
        req['learning_source'] = source
    return req, await post(client, s, h, 'start', req)


@pytest.mark.parametrize('source,ability', [('class:Cleric', 'wis'), ('magic_initiate:Wizard', 'int'), (None, 'wis')])
async def test_selected_source_completes_one_repair_and_replays_after_learning_removed(client, db_session, player_cast, source, ability):
    s, c, h = player_cast; dual(c); await db_session.commit()
    state = await view(client, s, c, h)
    assert [row['id'] for row in state['learning_source_options']] == ['class:Cleric', 'magic_initiate:Wizard']
    req, first = await begin(client, s, c, h, source)
    await db_session.refresh(s)
    saved = read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution
    assert saved.version == 4 and saved.learning_source.id == (source or 'class:Cleric')
    assert saved.learning_source.ability == ability
    assert (await finish(client, s, c, h, first))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert broken(c)[0]['repaired'] and not broken(c)[1]['repaired'] and world_tick(s) == 10
    assert c.equipment['gear'][0]['quantity'] == 2 and c.spell_slots == {'1st': 4, '2nd': 2}
    c.cantrips = []; c.feats = []; await db_session.commit()
    before = deepcopy((s.game_state, c.equipment, c.spell_slots))
    assert (await post(client, s, h, 'start', req))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert (s.game_state, c.equipment, c.spell_slots) == before
    changed = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h,
        json={**req, 'learning_source': 'magic_initiate:Druid'})
    assert changed.status_code == 409


@pytest.mark.parametrize('cls,focus', [('Cleric', 'Holy Symbol'), ('Druid', 'Yew Wand'), ('Bard', 'Lute')])
@pytest.mark.parametrize('selection', ['class', 'foreign', 'same_feat'])
async def test_focus_preview_and_command_use_exact_source(client, db_session, player_cast, cls, focus, selection):
    s, c, h = player_cast; dual(c, cls, cls if selection == 'same_feat' else 'Wizard')
    c.equipment = {**c.equipment, 'gear': [{'name': focus, 'held': True}, c.equipment['gear'][1]]}
    await db_session.commit()
    source = f'class:{cls}' if selection == 'class' else 'magic_initiate:' + (cls if selection == 'same_feat' else 'Wizard')
    state = await view(client, s, c, h, '?learning_source=' + source)
    assert bool(state['start_disabled_reason']) == (selection == 'foreign')
    req = body(c, state, spell_name='Mending', target=TARGET, learning_source=source)
    result = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert result.status_code == (400 if selection == 'foreign' else 200), result.text
    await reload(db_session, s, c)
    assert world_tick(s) == (0 if selection == 'foreign' else 1)


@pytest.mark.parametrize('source,change', [('class:Cleric', 'class'), ('class:Cleric', 'cantrips'),
    ('magic_initiate:Wizard', 'feat'), ('magic_initiate:Wizard', 'feat_class')])
async def test_lost_original_source_cannot_switch_to_remaining_grant(client, db_session, player_cast, source, change):
    s, c, h = player_cast; dual(c); await db_session.commit()
    req, first = await begin(client, s, c, h, source)
    await db_session.refresh(c)
    if change == 'class': c.char_class = 'Druid'
    elif change == 'cantrips': c.cantrips = []
    elif change == 'feat': c.feats = []
    else: c.feats = [{**c.feats[0], 'spellcasting_class': 'Druid'}]
    await db_session.commit(); await db_session.refresh(s)
    before = deepcopy((s.game_state, c.equipment, c.spell_slots))
    state = await view(client, s, c, h)
    assert state['known'] and state['casting']['interruption_reason'] == 'learning_source_lost'
    assert state['continue_disabled_reason'] is None
    await reload(db_session, s, c)
    assert (s.game_state, c.equipment, c.spell_slots) == before
    result = await post(client, s, h, 'continue', body(c, state, casting_id=first['casting_id']))
    assert result['phase'] == 'interrupted' and result['credited_rounds'] == 1
    await reload(db_session, s, c)
    assert world_tick(s) == 1 and not c.concentration and not broken(c)[0].get('repaired')
    assert (await post(client, s, h, 'start', req))['phase'] == 'interrupted'


@pytest.mark.parametrize('source', ['racial:Elf', 'magic_initiate:Druid', 'class:Wizard'])
async def test_unlearned_source_has_no_time_cost_or_progress(client, db_session, player_cast, source):
    s, c, h = player_cast; dual(c); await db_session.commit()
    state = await view(client, s, c, h, '?learning_source=' + source)
    assert state['start_disabled_reason']
    result = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h,
        json=body(c, state, spell_name='Mending', target=TARGET, learning_source=source))
    assert result.status_code == 409
    await reload(db_session, s, c)
    assert world_tick(s) == 0 and not read_gameplay_state(s).adjudication.long_castings


@pytest.mark.parametrize('source,visible', [('class:Druid', False), ('magic_initiate:Wizard', True)])
async def test_archdruid_counter_visibility_uses_bound_source(client, db_session, pair, source, visible):
    s, c, peer, h = pair; dual(c, 'Druid'); c.level = 20; await db_session.commit()
    _, first = await begin(client, s, c, h, source)
    assert first['awaiting_reaction'] is visible
    if visible:
        req = await response_choice(client, s, peer, h, 'decline')
        assert (await post(client, s, h, 'reaction', req))['phase'] == 'casting'
    await db_session.refresh(s); assert world_tick(s) == 1


@pytest.mark.parametrize('restriction', ['silenced', 'wild_shape', 'no_material'])
async def test_archdruid_cannot_waive_foreign_source_components(client, db_session, player_cast, restriction):
    s, c, h = player_cast; dual(c, 'Druid'); c.level = 20
    if restriction == 'silenced': c.conditions = ['silenced']
    elif restriction == 'wild_shape': c.class_resources = {'wild_shape_active': True}
    else: c.equipment = {**c.equipment, 'gear': c.equipment['gear'][1:]}
    await db_session.commit()
    assert not (await view(client, s, c, h, '?learning_source=class:Druid'))['start_disabled_reason']
    assert (await view(client, s, c, h, '?learning_source=magic_initiate:Wizard'))['start_disabled_reason']


@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_source_and_first_payment_commit_atomically_then_concurrent_retry(client, db_session, player_cast, monkeypatch, fault):
    s, c, h = player_cast; dual(c, 'Sorcerer'); c.level = 3
    c.class_resources = {'sorcery_points': 1, 'metamagic_known': ['subtle', 'distant']}
    await db_session.commit()
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=TARGET,
        learning_source='magic_initiate:Wizard', metamagic='subtle')
    commit = AsyncSession.commit
    async def fail(db):
        if fault == 'after': await commit(db)
        raise HTTPException(503, 'source commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        result = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
        assert result.status_code == 503
    await reload(db_session, s, c)
    assert world_tick(s) == (1 if fault == 'after' else 0)
    assert c.class_resources['sorcery_points'] == (0 if fault == 'after' else 1)
    first, repeated = await asyncio.gather(*(post(client, s, h, 'start', req) for _ in range(2)))
    assert first == repeated and first['credited_rounds'] == 1
    assert (await finish(client, s, c, h, first))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert world_tick(s) == 10 and c.class_resources['sorcery_points'] == 0


@pytest.mark.parametrize('version', [1, 2, 3])
async def test_legacy_versions_keep_original_missing_source_and_null_fingerprint(client, db_session, player_cast, version):
    s, c, h = player_cast
    if version == 3:
        c.char_class = 'Sorcerer'; c.level = 3
        c.class_resources = {'sorcery_points': 1, 'metamagic_known': ['subtle', 'distant']}
        await db_session.commit()
    req, first = await begin(client, s, c, h, **({'metamagic': 'subtle'} if version == 3 else {}))
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    execution = state.adjudication.long_castings[first['casting_id']].execution
    execution.version = version; execution.learning_source = None
    write_gameplay_state(s, state); await db_session.commit()
    assert (await post(client, s, h, 'start', {**req, 'learning_source': None}))['credited_rounds'] == 1
    assert (await finish(client, s, c, h, first))['phase'] == 'completed'
    await db_session.refresh(s)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution.learning_source is None


def test_saved_alias_and_legacy_feat_fields_resolve_distinct_grants_without_inventing_race():
    actor = {'char_class': '牧师', 'race': 'Elf', 'cantrips': ['补物'], 'class_resources': {
        'spell_identity_record': {'version': 1, 'bindings': {'补物': '5e_2014:spell:mending'}}},
        'feats': [{'name': '魔法学徒', 'spell_class': 'Wizard', 'learned_cantrips': ['补物', 'Light']}]}
    assert [row['id'] for row in source_options(actor)] == ['class:Cleric', 'magic_initiate:Wizard']
    assert resolve_source(actor).ability == 'wis'
    assert resolve_source(actor, 'magic_initiate:Wizard').ability == 'int'


async def test_ai_uses_saved_feat_source_until_human_takes_back_control(client, db_session, fighter_battle, monkeypatch):
    s, c, combat, h = fighter_battle; equip(c); dual(c)
    enter_combat_clock(s, combat); await db_session.commit()
    decision = mock_enemy_turn(monkeypatch, c.id)
    original, first = await begin(client, s, c, h, 'magic_initiate:Wizard')
    await control(client, s, c, h)
    for number in range(1, 11):
        req, result = await ai(client, db_session, s, combat, h)
        assert result['spell_result']['credited_rounds'] == number
        assert (await ai(client, db_session, s, combat, h, req))[1] == result
        await ai(client, db_session, s, combat, h)
    await control(client, s, c, h, 'human')
    assert (await post(client, s, h, 'start', original))['phase'] == 'completed'
    await reload(db_session, s, c)
    saved = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert saved.execution.learning_source.id == 'magic_initiate:Wizard'
    assert world_tick(s) == 10 and decision.await_count == 10 and broken(c)[0]['repaired']


async def test_room_leave_and_claim_keep_source_and_current_operator_permissions(client, db_session, player_cast, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    s, c, guest_headers = player_cast; dual(c)
    host = User(id=str(uuid4()), username='source-host', password_hash='unused')
    db_session.add(host); await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'SOURCE70'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    db_session.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': 'Bearer ' + create_token(host.id, host.username)}
    original, first = await begin(client, s, c, guest_headers, 'magic_initiate:Wizard')
    assert (await client.get(f'/game/sessions/{s.id}/casting/{c.id}', headers=host_headers)).status_code == 403
    assert (await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)).status_code == 200
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers, json={'character_id': c.id})
    assert claimed.status_code == 200, claimed.text
    assert (await view(client, s, c, host_headers))['casting']['learning_source_label'] == '魔法学徒 · 法师'
    assert (await post(client, s, host_headers, 'start', original))['credited_rounds'] == 1
    assert (await finish(client, s, c, host_headers, first))['phase'] == 'completed'
    denied = await client.post(f'/game/sessions/{s.id}/casting/start', headers=guest_headers, json=original)
    assert denied.status_code == 403
    await reload(db_session, s, c)
    assert world_tick(s) == 10 and broken(c)[0]['repaired']
