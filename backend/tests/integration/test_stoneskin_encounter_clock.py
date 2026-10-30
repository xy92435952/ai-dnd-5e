"""Seeded executor effects exercise lifecycle; non-party admission stays closed."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import set_concentration_with_cleanup, _source_map
from services.combat_core_spell_service import apply_core_spell
from services.concentration_identity_service import INSTANCE_KEY
from services.stoneskin_service import apply_stoneskin, advance_stoneskin_clock
from tests.integration.test_stoneskin import prepare, friend, fighter_battle, internal_stoneskin  # noqa: F401
from tests.integration.test_weapon_bond_endpoints import bond_character, request_body  # noqa: F401
from tests.integration.test_know_your_enemy import observer  # noqa: F401

pytestmark = pytest.mark.integration


async def seeded(db, fixture, source_kind='enemy', target_kind='self', rounds=600):
    session, hero, combat, _ = fixture
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'ward', 'name': 'Ward'})
    source = hero if source_kind == 'party' else enemies[0]
    target = source if target_kind == 'self' else hero if target_kind == 'party' else enemies[1]
    session.game_state = {**session.game_state, 'enemies': enemies, 'clock_test_marker': 'preserve'}
    await set_concentration_with_cleanup(db, session, source, '石皮')
    applied = await apply_core_spell(db, kind='stoneskin', caster=source,
        caster_id=source.id if source_kind == 'party' else source['id'], spell_level=4,
        enemies=enemies, target_ids=[target.id if not isinstance(target, dict) else target['id']], session=session)
    assert applied.enemies_changed is (isinstance(source, dict) or isinstance(target, dict))
    await advance_stoneskin_clock(db, session, source, elapsed_rounds=600-rounds, enemies=enemies)
    combat.entity_positions = {**combat.entity_positions, 'ward': {'x': 5, 'y': 6}}
    flag_modified(session, 'game_state')
    await db.commit()
    await db.refresh(session)
    await db.refresh(hero)
    return source, target


def actors(session, hero, source_kind, target_kind):
    source = hero if source_kind == 'party' else session.game_state['enemies'][0]
    target = source if target_kind == 'self' else hero if target_kind == 'party' else session.game_state['enemies'][1]
    return source, target


def value(entity, field):
    return entity.get(field) if isinstance(entity, dict) else getattr(entity, field)


@pytest.mark.parametrize('source_kind,target_kind', [('party','enemy'), ('enemy','party'), ('enemy','self'), ('enemy','enemy')])
async def test_encounter_effect_counts_only_source_and_persists_expiration(db_session, fighter_battle, source_kind, target_kind):
    from services.combat_condition_duration_service import tick_enemy_conditions, tick_character_conditions
    session, hero, _, _ = fighter_battle
    await seeded(db_session, fighter_battle, source_kind, target_kind, rounds=2)
    source, target = actors(session, hero, source_kind, target_kind)
    (tick_enemy_conditions if isinstance(target, dict) else tick_character_conditions)(target)
    assert value(target, 'condition_durations')['stoneskin']['duration_rounds'] == 2
    await advance_stoneskin_clock(db_session, session, source)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    source, target = actors(session, hero, source_kind, target_kind)
    assert value(target, 'condition_durations')['stoneskin']['duration_rounds'] == 1
    assert value(source, 'class_resources')[INSTANCE_KEY]['timed_effect']['duration_rounds'] == 1
    await advance_stoneskin_clock(db_session, session, source)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    source, target = actors(session, hero, source_kind, target_kind)
    assert value(source, 'concentration') is None
    assert 'stoneskin' not in value(target, 'conditions')
    assert not _source_map(target).get('stoneskin')
    assert session.game_state['clock_test_marker'] == 'preserve'


@pytest.mark.parametrize('target_kind', ['self', 'party', 'enemy'])
async def test_real_enemy_turn_and_duplicate_command_tick_once(client, db_session, fighter_battle, monkeypatch, target_kind):
    session, hero, combat, headers = fighter_battle
    await seeded(db_session, fighter_battle, target_kind=target_kind, rounds=2)
    combat.current_turn_index = 1
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'dodge', 'reason': 'fixed', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': '1:1:target', 'combat_id': combat.id}
    responses = await asyncio.gather(*(client.post(url+'/ai-turn', headers=headers, json=body) for _ in range(2)))
    # Ordinary AI turns reject a stale token; only saved return commands replay
    # a receipt. In either contract a duplicate must never tick a second time.
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    await db_session.refresh(session)
    await db_session.refresh(hero)
    source, target = actors(session, hero, 'enemy', target_kind)
    assert value(target, 'condition_durations')['stoneskin']['duration_rounds'] == 1
    assert value(source, 'class_resources')[INSTANCE_KEY]['timed_effect']['duration_rounds'] == 1
    assert decision.await_count == 1
    snapshot = (await client.get(url, headers=headers)).json()
    target_id = value(target, 'id')
    assert snapshot['entities'][target_id]['condition_durations']['stoneskin']['duration_rounds'] == 1
    assert INSTANCE_KEY not in snapshot['entities']['target'].get('class_resources', {})


@pytest.mark.parametrize('after_commit', [False, True])
async def test_expiration_commit_failure_and_original_turn_retry(client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.combat import ai_turn
    session, hero, combat, headers = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party', rounds=1)
    combat.current_turn_index = 1
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'reason': 'fixed', '_planned': True}))
    original = ai_turn.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('stone clock commit fault')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    url, body = f'/game/combat/{session.id}/ai-turn', {'expected_turn_token': '1:1:target', 'combat_id': combat.id}
    with pytest.raises(RuntimeError, match='stone clock commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', original)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert ('stoneskin' in hero.conditions) is (not after_commit)
    assert bool(session.game_state['enemies'][0]['concentration']) is (not after_commit)
    first = await client.post(url, headers=headers, json=body)
    replay = await client.post(url, headers=headers, json=body)
    assert first.status_code == (409 if after_commit else 200), first.text
    assert replay.status_code == 409
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert 'stoneskin' not in hero.conditions and session.game_state['enemies'][0]['concentration'] is None


@pytest.mark.parametrize('source_kind,target_kind', [('party','enemy'), ('enemy','party'), ('enemy','self'), ('enemy','enemy')])
async def test_http_dispel_ends_matching_enemy_or_party_clock(client, db_session, fighter_battle, source_kind, target_kind):
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    await seeded(db_session, fighter_battle, source_kind, target_kind)
    _, target = actors(session, hero, source_kind, target_kind)
    body.update(spell_name='消除魔法', spell_level=4, target_id=value(target, 'id'))
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/spell', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    source, target = actors(session, hero, source_kind, target_kind)
    assert value(source, 'concentration') is None
    assert 'stoneskin' not in value(target, 'conditions')
    assert hero.spell_slots['4th'] == 1
    assert session.game_state['clock_test_marker'] == 'preserve'


async def test_live_copied_enemies_are_used_after_dispel(db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    await seeded(db_session, fighter_battle)
    live = deepcopy(session.game_state['enemies'])
    live[0]['hp_current'] = 17
    await apply_core_spell(db_session, kind='dispel', caster=hero, caster_id=hero.id,
        spell_level=4, enemies=live, target_ids=['target'], session=session)
    await db_session.commit()
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 17
    assert enemy['concentration'] is None and 'stoneskin' not in enemy['conditions']


async def test_overlapping_enemy_sources_do_not_restore_expired_clock(db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party', rounds=2)
    first, second = session.game_state['enemies']
    await set_concentration_with_cleanup(db_session, session, second, '石皮')
    apply_stoneskin(second, hero, spell_level=4)
    await advance_stoneskin_clock(db_session, session, second, elapsed_rounds=590)
    await advance_stoneskin_clock(db_session, session, first, elapsed_rounds=2)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 10
    await advance_stoneskin_clock(db_session, session, second, elapsed_rounds=10)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert 'stoneskin' not in hero.conditions
    assert all(e['concentration'] is None for e in session.game_state['enemies'])


async def enemy_cast_setup(db, fixture, monkeypatch, invalid=None):
    session, hero, combat, _ = fixture
    enemies = deepcopy(session.game_state['enemies'])
    source = enemies[0]
    source.update(known_spells=['石皮'], prepared_spells=['石皮'], spell_slots={'4th': 2},
        equipment={'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}], 'gold': 321},
        concentration=None, class_resources={})
    if invalid == 'material':
        source['equipment']['gear'] = []
    enemies.append({**deepcopy(source), 'id': 'ward', 'name': 'Other'})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.current_turn_index = 1
    combat.entity_positions = {**combat.entity_positions, 'ward': {'x': 6, 'y': 6}}
    await db.commit()
    target_id = hero.id if invalid == 'other_party' else 'ward' if invalid == 'other_enemy' else 'target'
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'spell', 'action_name': '石皮', 'spell_level': 4, 'target_id': target_id, '_planned': True}))
    return f'/game/combat/{session.id}/ai-turn', {'expected_turn_token': '1:1:target', 'combat_id': combat.id}


@pytest.mark.parametrize('invalid', [None, 'material', 'other_party', 'other_enemy'])
async def test_enemy_self_cast_pays_once_and_does_not_assume_others_willing(
        client, db_session, fighter_battle, internal_stoneskin, monkeypatch, invalid):
    session, _, _, headers = fighter_battle
    url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, invalid)
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    await db_session.refresh(session)
    source = session.game_state['enemies'][0]
    if invalid:
        assert source['spell_slots']['4th'] == 2 and not source.get('concentration')
        assert source['equipment']['gear'] == ([] if invalid == 'material' else [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}])
    else:
        assert source['spell_slots']['4th'] == 1 and source['concentration'] == '石皮'
        assert source['equipment']['gold'] == 321 and source['equipment']['gear'][0]['quantity'] == 1
        assert source['condition_durations']['stoneskin']['duration_rounds'] == 599


@pytest.mark.parametrize('after_commit', [False, True])
async def test_enemy_self_cast_commit_failure_does_not_double_charge(
        client, db_session, fighter_battle, internal_stoneskin, monkeypatch, after_commit):
    from api.combat import ai_turn
    session, _, _, headers = fighter_battle
    url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch)
    original = ai_turn.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('enemy stone cast commit fault')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='enemy stone cast commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', original)
    await db_session.refresh(session)
    source = session.game_state['enemies'][0]
    assert source['spell_slots']['4th'] == source['equipment']['gear'][0]['quantity'] == (1 if after_commit else 2)
    assert bool(source.get('concentration')) is after_commit
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == (409 if after_commit else 200), result.text
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    await db_session.refresh(session)
    source = session.game_state['enemies'][0]
    assert source['spell_slots']['4th'] == source['equipment']['gear'][0]['quantity'] == 1
    assert source['condition_durations']['stoneskin']['duration_rounds'] == 599


@pytest.mark.parametrize('interrupted', [False, True])
async def test_manual_end_then_party_rest_advances_enemy_clock_once_and_replays(
        client, db_session, fighter_battle, interrupted):
    from schemas.gameplay import WorldEvent
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, hero, combat, headers = fighter_battle
    await friend(db_session, fighter_battle)  # two participants must not double tick the NPC source
    await seeded(db_session, fighter_battle, target_kind='party')
    end = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': 'end-clock-battle'})
    assert end.status_code == 200, end.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 600
    if interrupted:
        state = read_gameplay_state(session)
        state.world.events['alarm'] = WorldEvent(id='alarm', due_minute=30, description='Alarm', interrupts_rest=True)
        write_gameplay_state(session, state)
        await db_session.commit()
    url = f'/game/sessions/{session.id}/rest?rest_type=short'
    body = {'request_id': 'rest-clock-battle'}
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    assert first.json()['elapsed_minutes'] == (30 if interrupted else 60)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    if interrupted:
        assert hero.condition_durations['stoneskin']['duration_rounds'] == 300
    else:
        assert 'stoneskin' not in hero.conditions and session.game_state['enemies'][0]['concentration'] is None
        assert 'stoneskin' in next(r for r in first.json()['characters'] if r['character_id'] == hero.id)['conditions_removed']


async def test_exploration_round_and_dm_minutes_advance_each_source_once(db_session, fighter_battle):
    import json
    from services.mage_armor_command_service import advance_exploration_action
    from services.state_applicator import StateApplicator
    session, hero, combat, _ = fighter_battle
    ally = await friend(db_session, fighter_battle)
    await seeded(db_session, fighter_battle, target_kind='party')
    session.combat_active = False
    await db_session.delete(combat)
    await db_session.commit()
    for _ in range(10):
        await advance_exploration_action(db_session, session, 'test-clock')
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 590
    await StateApplicator(db_session).apply(session, json.dumps({'narrative': 'Time passes.',
        'state_delta': {'time_cost_minutes': 2}}), characters=[hero, ally])
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 570
    assert session.game_state['enemies'][0]['class_resources'][INSTANCE_KEY]['timed_effect']['duration_rounds'] == 570


async def source_on_actor(db, session, actor):
    source = {'id': 'stone-source', 'name': 'Source', 'hp_current': 30, 'conditions': [], 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [source]}
    await set_concentration_with_cleanup(db, session, source, '石皮')
    apply_stoneskin(source, actor, spell_level=4)
    flag_modified(session, 'game_state')
    await db.commit()


@pytest.mark.parametrize('interrupted', [False, True])
async def test_weapon_bond_interval_uses_actual_elapsed_time(client, db_session, bond_character, interrupted):
    from schemas.gameplay import WorldEvent
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    hero, session, headers = bond_character
    await source_on_actor(db_session, session, hero)
    if interrupted:
        state = read_gameplay_state(session)
        state.world.events['alarm'] = WorldEvent(id='alarm', due_minute=30, description='Alarm', interrupts_rest=True)
        write_gameplay_state(session, state)
        await db_session.commit()
    body = await request_body(client, hero, headers, item_name='Dagger')
    url = f'/characters/{hero.id}/weapon-bond'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    if interrupted:
        assert hero.condition_durations['stoneskin']['duration_rounds'] == 300
    else:
        assert 'stoneskin' not in hero.conditions and session.game_state['enemies'][0]['concentration'] is None


async def test_observation_minute_does_not_repeat_on_replay(client, db_session, observer):
    hero, session, headers = observer
    await source_on_actor(db_session, session, hero)
    body = await request_body(client, hero, headers, target_id='world:guard', characteristics=['str', 'dex'])
    url = f'/characters/{hero.id}/know-your-enemy'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 590


@pytest.mark.parametrize('interrupted', [False, True])
async def test_preparation_interval_with_npc_source(client, db_session, sample_character, sample_session, sample_user, interrupted):
    from tests.integration.test_spell_preparation_timing import wizard, prepare as prepare_list
    from tests.integration.test_campaign_character_commands import headers
    from services.gameplay_domain import initialize_gameplay, write_gameplay_state
    from schemas.gameplay import WorldEvent
    first, second = await wizard(db_session, sample_character)
    state = initialize_gameplay(sample_session, [sample_character])
    if interrupted:
        state.world.events['alarm'] = WorldEvent(id='alarm', due_minute=1, description='Alarm', interrupts_rest=True)
        write_gameplay_state(sample_session, state)
    await source_on_actor(db_session, sample_session, sample_character)
    auth = await headers(client, sample_user)
    result, body = await prepare_list(client, sample_character, auth, [first, second])
    assert result.status_code == 200, result.text
    assert (await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)).json() == result.json()
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    expected = 590 if interrupted else 570
    assert sample_character.condition_durations['stoneskin']['duration_rounds'] == expected
    assert sample_session.game_state['enemies'][0]['class_resources'][INSTANCE_KEY]['timed_effect']['duration_rounds'] == expected
