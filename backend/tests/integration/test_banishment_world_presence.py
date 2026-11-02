"""Planar absence remains a world fact after the combat ledger is gone."""
import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState
from schemas.gameplay import WorldEntity, WorldPatch
from services.banishment_world_service import LEDGER, present_in_scene
from services.combat_banishment_service import (
    begin_banishment, end_banishments_for_caster, advance_banishments, retry_banishment_returns,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import apply_world_patch
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, *, native='astral', character=False):
    session, hero, combat, _ = battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id'] = 'sentinel'
    enemies[0]['class_resources'] = {'native_plane': native, 'current_location_id': 'mine'}
    session.game_state = {**session.game_state, 'enemies': enemies,
        'location_graph': {'current_location_id': 'mine', 'nodes': [], 'edges': []}}
    session.current_scene = 'Mine entrance'
    state = read_gameplay_state(session)
    state.world.entities['sentinel'] = WorldEntity(id='sentinel', name=enemies[0]['name'], kind='npc',
        location_id='mine', state={'hp_current': 1000, 'dead': False, 'life_state': 'alive', 'present': True, 'mood': 'wary'})
    write_gameplay_state(session, state)
    if character:
        enemies[0]['concentration'] = 'Banishment'
        hero.class_resources = {**hero.class_resources, 'native_plane': native}
        session.game_state = {**session.game_state, 'enemies': enemies}
        source, target = 'target', hero.id
    else:
        hero.concentration = 'Banishment'
        source, target = hero.id, 'target'
    await db.commit()
    await begin_banishment(db, session=session, combat=combat, caster_id=source,
        target_ids=[target], spell_level=4, cast_id='world-presence')
    await db.commit()
    return source, target


@pytest.mark.parametrize('native', ['material', 'astral'])
@pytest.mark.parametrize('mature', [False, True])
async def test_world_npc_absence_and_return_survive_http_end_and_reload(client, db_session, fighter_battle, native, mature):
    session, hero, combat, headers = fighter_battle
    source, target = await setup(db_session, fighter_battle, native=native)
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None and not npc.state['present'] and npc.state['banishment_status'] == 'active'
    assert npc.state['hp_current'] == 1000 and npc.state['life_state'] == 'alive'
    before = deepcopy(session.game_state)
    for _ in range(2):
        snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert LEDGER not in snapshot.text and 'destination_plane' not in snapshot.text
        visible = snapshot.json()['game_state']['gameplay']['world']['entities']['sentinel']
        assert 'current_plane' not in visible['state'] and 'native_plane' not in snapshot.json()['game_state']['enemies'][0]['class_resources']
    await db_session.refresh(session)
    assert session.game_state == before
    if mature:
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
        await db_session.commit()
    body = {'combat_id': combat.id, 'request_id': str(uuid4())}
    url = f'/game/combat/{session.id}/end'
    replies = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json() and replies[0].json()['combat_over']
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    npc = read_gameplay_state(session).world.entities['sentinel']
    away = not mature or native == 'astral'
    assert enemy['hp_current'] == 1000 and npc.state['hp_current'] == 1000 and npc.state['life_state'] == 'alive'
    assert npc.location_id == (None if away else 'mine') and npc.state['present'] is (not away)
    assert ('banishment' in enemy['class_resources']) is (not mature)
    assert present_in_scene(enemy, session) is (not away)
    if not mature:
        assert enemy['class_resources']['banishment']['status'] == 'active'
        assert npc.state['banishment_status'] == 'active'
    elif away:
        assert npc.state['current_plane'] == 'astral' and npc.state['departed']
        assert enemy['class_resources']['world_presence'] == {'status': 'departed', 'reason': 'banishment'}
    else:
        assert 'current_plane' not in enemy['class_resources'] and 'banishment_status' not in npc.state
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None


async def test_blocked_return_keeps_world_absence_until_real_space_exists(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    source, _ = await setup(db_session, fighter_battle)
    combat.grid_data = {**combat.grid_data, **{f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}}
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=source)
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.state['banishment_status'] == 'return_pending' and npc.location_id is None
    saved = deepcopy(session.game_state[LEDGER])
    await retry_banishment_returns(db_session, session=session, combat=combat)
    assert session.game_state[LEDGER] == saved
    combat.grid_data = {**combat.grid_data, '6_5': 'floor'}
    await retry_banishment_returns(db_session, session=session, combat=combat)
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id == 'mine' and npc.state['present'] and not npc.state.get('departed')
    assert 'banishment_status' not in npc.state


@pytest.mark.parametrize('ending', [False, True])
async def test_world_presence_and_planar_changes_rollback_together(db_session, fighter_battle, ending):
    session, hero, combat, _ = fighter_battle
    source, _ = await setup(db_session, fighter_battle)
    before = (deepcopy(session.game_state), deepcopy(combat.entity_positions), deepcopy(combat.grid_data))
    if ending:
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
    else:
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=source)
    await db_session.flush()
    await db_session.rollback()
    for item in (session, combat):
        await db_session.refresh(item)
    assert (session.game_state, combat.entity_positions, combat.grid_data) == before


async def test_narrative_cannot_reinsert_absent_npc_or_erase_its_plane(db_session, fighter_battle):
    from services.know_your_enemy_service import observation_targets
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    before = read_gameplay_state(session).world.entities['sentinel'].state
    apply_world_patch(session, WorldPatch(entities=[WorldEntity(id='sentinel', kind='npc', name='Sentinel',
        location_id='mine', state={'present': True, 'departed': False, 'current_plane': 'material',
            'banishment_status': 'returned', 'mood': 'friendly'})]), source_action_id='dm-patch')
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None and npc.state['current_plane'] == before['current_plane']
    assert not npc.state['present'] and npc.state['banishment_status'] == 'active' and npc.state['mood'] == 'friendly'
    assert not any(t['id'] == 'world:sentinel' for t in await observation_targets(db_session, session, hero))


async def test_same_monster_template_does_not_merge_two_creatures_into_one_world_npc(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    # Restore, then cast again with two distinct combatants sharing one authored template.
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'second'})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 7, 'y': 5}}
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['target'], spell_level=4, cast_id='ambiguous')
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id == 'mine' and npc.state['present'] and 'banishment_status' not in npc.state


async def test_departed_character_stays_in_roster_but_not_rest_context_or_new_combat(client, db_session, fighter_battle):
    from services.character_roster import CharacterRoster
    from services.context_builder_snapshots import build_game_state_payload
    from services.game_combat_setup_service import init_combat
    from services.dnd_rules import calc_derived
    session, hero, combat, headers = fighter_battle
    ally = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Remaining ally',
        char_class='Fighter', race='Human', level=3, hp_current=5, is_player=False,
        ability_scores=deepcopy(hero.ability_scores), derived=calc_derived('Fighter', 3, hero.ability_scores),
        class_resources={}, conditions=[], condition_durations={})
    db_session.add(ally)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    source, _ = await setup(db_session, fighter_battle, character=True)
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    end = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert end.status_code == 200, end.text
    for item in (session, hero, ally):
        await db_session.refresh(item)
    original_hp, original_owner = hero.hp_current, hero.user_id
    assert hero.class_resources['world_presence']['status'] == 'departed' and 'banishment' not in hero.class_resources
    roster = CharacterRoster(db_session, session)
    assert {c.id for c in await roster.party()} == {hero.id, ally.id}
    assert [c.id for c in await roster.present_party()] == [ally.id]
    context = build_game_state_payload(session=session, characters=await roster.party(), combat_state=None)
    assert [c['id'] for c in context['characters']] == [ally.id]
    assert context['characters'][0]['controller']['kind'] == 'ai'
    assert context['absent_party'][0]['id'] == hero.id and context['absent_party'][0]['life_state'] != 'dead'
    denied = await client.post('/game/action', headers=headers, json={'session_id': session.id,
        'character_id': hero.id, 'action_text': 'I open the door', 'idempotency_key': str(uuid4())})
    assert denied.status_code in {400, 409}, denied.text
    rest = await client.post(f'/game/sessions/{session.id}/rest', headers=headers,
        json={'request_id': str(uuid4())})
    assert rest.status_code == 200, rest.text
    for item in (session, hero, ally):
        await db_session.refresh(item)
    assert hero.hp_current == original_hp and hero.user_id == original_owner and ally.hp_current > 5
    await init_combat(session=session, initial_enemies=[{'name': 'New enemy', 'hp_current': 10}],
        characters=await CharacterRoster(db_session, session).party(), module=None, db=db_session)
    await db_session.commit()
    new = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert hero.id not in new.entity_positions and ally.id in new.entity_positions
    assert hero.id not in {row['character_id'] for row in new.turn_order}


@pytest.mark.parametrize('two_stage', [False, True])
async def test_real_cast_and_concentration_command_preserve_world_facts(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, two_stage):
    from tests.integration.test_banishment_cast import setup as casting_setup
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    await db_session.commit()
    url, body = await casting_setup(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[1])
    if two_stage:
        prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        body = {'pending_spell_id': prepared.json()['pending_spell_id']}
    endpoint = '/spell-confirm' if two_stage else '/spell'
    await db_session.refresh(session)
    revision_before = session.session_revision
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert 'current_location_id' not in first.text
    assert (await client.post(url+endpoint, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(session)
    assert session.session_revision == revision_before + 1
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None and npc.state['banishment_status'] == 'active'
    entries = session.game_state[LEDGER]
    assert sum(row['status'] == 'active' for row in entries.values()) == 1
    end = await client.post(url+'/concentration/end', headers=headers,
        json={'combat_id': combat.id, 'character_id': hero.id, 'request_id': str(uuid4())})
    assert end.status_code == 200, end.text
    assert 'current_location_id' not in end.text
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id == 'mine' and npc.state['present'] and not npc.state.get('banishment_status')
    assert session.session_revision == revision_before + 2


@pytest.mark.parametrize('mature', [False, True])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_world_end_commit_fault_and_replay(client, db_session, fighter_battle, monkeypatch, mature, after_commit):
    from api.combat import ai_end
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    if mature:
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
        await db_session.commit()
    before = deepcopy(session.game_state)
    body = {'combat_id': combat.id, 'request_id': str(uuid4())}
    commit = ai_end.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await commit(db, session, **options)
        raise RuntimeError('world end commit fault')
    monkeypatch.setattr(ai_end, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='world end commit fault'):
        await client.post(f'/game/combat/{session.id}/end', headers=headers, json=body)
    monkeypatch.setattr(ai_end, 'commit_revisioned', commit)
    await db_session.refresh(session)
    if not after_commit:
        assert session.game_state == before and session.combat_active
    done = await client.post(f'/game/combat/{session.id}/end', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None
    assert npc.state['hp_current'] == 1000 and not npc.state['dead']
    assert ('banishment' in session.game_state['enemies'][0]['class_resources']) is (not mature)


async def test_departed_world_npc_cannot_be_recreated_in_the_next_encounter(client, db_session, fighter_battle):
    from fastapi import HTTPException
    from services.game_combat_setup_service import init_combat
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    done = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert done.status_code == 200, done.text
    await db_session.refresh(session)
    name = read_gameplay_state(session).world.entities['sentinel'].name
    with pytest.raises(HTTPException) as rejected:
        await init_combat(session=session, initial_enemies=[{'name': name, 'hp_current': 1000}],
            characters=[hero], module=None, db=db_session)
    assert rejected.value.status_code == 409
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None


@pytest.mark.parametrize('enemy_caster', [False, True])
async def test_ai_cast_persists_world_presence_and_revision(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, enemy_caster):
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    from tests.integration.test_banishment_cast import setup as casting_setup
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    await db_session.commit()
    url, _ = await casting_setup(db_session, fighter_battle, monkeypatch)
    target_id = hero.id if enemy_caster else 'target'
    if enemy_caster:
        hero.class_resources = {}
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(known_spells=['驱逐术'], spell_slots={'4th': 2},
            equipment={'gear': ['Component Pouch']},
            derived={**enemies[0]['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 4}})
        session.game_state = {**session.game_state, 'enemies': enemies}
        combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    else:
        set_character_control(session, hero, user_id=None)
    await db_session.commit()
    revision = session.session_revision
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '驱逐术',
        'spell_level': 4, 'target_id': target_id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    combat_server_dice(d20=[1])
    body = {'expected_turn_token': f'1:0:{"target" if enemy_caster else hero.id}', 'request_id': str(uuid4())}
    result = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert result.status_code == 200, result.text
    for item in (session, hero, combat):
        await db_session.refresh(item)
    assert target_id not in combat.entity_positions
    assert session.session_revision == revision + 1
    assert any(row['target_id'] == target_id and row['status'] == 'active' for row in session.game_state[LEDGER].values())
    if enemy_caster:
        assert not present_in_scene(hero, session)
    else:
        npc = read_gameplay_state(session).world.entities['sentinel']
        assert npc.location_id is None and npc.state['banishment_status'] == 'active'
    assert decision.await_count == 1


async def test_ready_release_world_presence_survives_parent_replay(client, db_session, shield_battle,
        monkeypatch, combat_turn_intent, combat_server_dice):
    from tests.integration.test_banishment_cast import setup as casting_setup
    from tests.ready_trigger_helpers import release_saved_ready
    session, caster, combat, headers, _, ward = shield_battle
    url, _ = await casting_setup(db_session, shield_battle, monkeypatch)
    ward.class_resources = {'current_location_id': 'mine'}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine'}}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1])
    ready = await client.post(url+'/ready-action', headers=headers, json={'entity_id': caster.id,
        'action_type': 'spell', 'target_id': ward.id, 'trigger': 'target_moves',
        'spell_name': '驱逐术', 'spell_level': 4, 'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    body = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    waiting = await client.post(url+'/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(session)
    revision = session.session_revision
    await release_saved_ready(client, url, headers)
    released = await client.post(url+'/move', headers=headers, json=body)
    assert released.status_code == 200, released.text
    for item in (session, ward, caster):
        await db_session.refresh(item)
    assert not present_in_scene(ward, session) and ward.class_resources['current_location_id'] is None
    assert session.session_revision == revision + 1 and caster.spell_slots['4th'] == 1
    saved = deepcopy(session.game_state[LEDGER])
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == released.json()
    await db_session.refresh(session)
    assert session.game_state[LEDGER] == saved and session.session_revision == revision + 1
    returned = await client.post(url+'/concentration/end', headers=headers,
        json={'combat_id': combat.id, 'character_id': caster.id, 'request_id': str(uuid4())})
    assert returned.status_code == 200, returned.text
    for item in (session, ward):
        await db_session.refresh(item)
    assert present_in_scene(ward, session) and ward.class_resources['current_location_id'] == 'mine'


async def test_world_damage_return_survives_smite_enemy_snapshot(client, db_session, fighter_battle, combat_server_dice):
    from services.combat_smite_service import build_pending_smite, smite_turn_token
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    hero.char_class, hero.level, hero.concentration = 'Paladin', 5, None
    hero.spell_slots = {'1st': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({'id': 'caster', 'name': 'Enemy caster', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10}, 'concentration': 'Banishment'})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'caster': {'x': 5, 'y': 6}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='caster',
        target_ids=['target'], spell_level=4, cast_id='smite-world-return')
    pending = build_pending_smite(combat, target_id='caster', target_name='Enemy caster', is_crit=False, source='test')
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states.get(hero.id, {}), 'pending_smite': pending}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    body = {'character_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': smite_turn_token(combat),
        'pending_smite_id': pending['pending_smite_id'], 'slot_level': 1}
    url = f'/game/combat/{session.id}/smite'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    for item in (session, hero, combat):
        await db_session.refresh(item)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id == 'mine' and npc.state['present'] and not npc.state.get('banishment_status')
    assert 'target' in combat.entity_positions
    assert next(row for row in session.game_state[LEDGER].values() if row['cast_id'] == 'smite-world-return')['status'] == 'returned'
    assert hero.spell_slots['1st'] == 1


async def test_narrative_cannot_damage_or_duplicate_departed_party_member(db_session, fighter_battle):
    from services.state_applicator import StateApplicator
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle, character=True)
    before_hp = hero.hp_current
    await StateApplicator(db_session).apply(session=session, characters=[hero], combat_state=combat,
        result_json=json.dumps({'action_type': 'narrative', 'narrative': 'A local event',
            'state_delta': {'characters': [{'id': hero.id, 'hp_change': -5}],
                'world_changes': {'entities': [{'id': hero.id, 'name': hero.name, 'kind': 'npc', 'location_id': 'mine'}]}}}))
    await db_session.commit()
    for item in (session, hero):
        await db_session.refresh(item)
    assert hero.hp_current == before_hp and not present_in_scene(hero, session)
    assert hero.id not in read_gameplay_state(session).world.entities
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id='target')
    await StateApplicator(db_session).apply(session=session, characters=[hero], combat_state=combat,
        result_json=json.dumps({'action_type': 'narrative', 'narrative': 'The same event after returning',
            'state_delta': {'characters': [{'id': hero.id, 'hp_change': -5}]}}))
    await db_session.commit()
    await db_session.refresh(hero)
    assert hero.hp_current == before_hp - 5


async def test_legacy_departed_record_is_migrated_before_combat_cleanup(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    # Older saved combats have a departed spell record, but no world ledger.
    state = read_gameplay_state(session)
    npc = state.world.entities['sentinel']
    npc.location_id = 'mine'
    npc.state = {'present': True, 'hp_current': 1000, 'dead': False, 'life_state': 'alive'}
    write_gameplay_state(session, state)
    session.game_state = {key: value for key, value in session.game_state.items() if key != LEDGER}
    await db_session.commit()
    end = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert end.status_code == 200 and end.json()['combat_over'], end.text
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None and not npc.state['present'] and npc.state['banishment_status'] == 'departed'
    assert npc.state['current_plane'] == 'astral' and npc.state['life_state'] == 'alive' and npc.state['hp_current'] == 1000
    enemy = session.game_state['enemies'][0]
    assert enemy['class_resources']['world_presence']['status'] == 'departed'
    assert 'banishment' not in enemy['class_resources']
