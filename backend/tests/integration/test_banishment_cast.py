"""B06 cast commands through the production admission policy, enabled by C."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_banishment_service import LEDGER_KEY
from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, monkeypatch):
    session, hero, combat, _ = battle[:4]
    hero.char_class, hero.level, hero.subclass = 'Wizard', 9, None
    hero.ability_scores = {**hero.ability_scores, 'int': 18}
    hero.derived = calc_derived('Wizard', 9, hero.ability_scores)
    hero.known_spells = hero.prepared_spells = ['驱逐术', '祝福术']
    hero.spell_slots = {'1st': 2, '4th': 2, '5th': 2}
    hero.equipment = {**(hero.equipment or {}), 'gear': ['Component Pouch']}
    await db.commit()
    return f'/game/combat/{session.id}', {'request_id': str(uuid4()), 'combat_id': combat.id,
        'caster_id': hero.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}',
        'spell_name': '驱逐术', 'spell_level': 4, 'target_id': 'target'}


@pytest.mark.parametrize('two_stage', [False, True])
@pytest.mark.parametrize('saved', [False, True])
async def test_cast_reload_receipt_and_public_snapshot(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, two_stage, saved):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[20 if saved else 2])
    if two_stage:
        prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        body, endpoint = {'pending_spell_id': prepared.json()['pending_spell_id']}, '/spell-confirm'
    else:
        endpoint = '/spell'
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert 'banishment_results' in str(first.json())
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术'
    assert combat.turn_states[hero.id]['action_used']
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 1000
    assert ('target' in combat.entity_positions) is saved
    assert ('incapacitated' in enemy.get('conditions', [])) is not saved
    before = deepcopy(combat.grid_data)
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    assert LEDGER_KEY not in snapshot.json()['grid_data']
    assert 'destination_plane' not in str(snapshot.json())
    if not saved:
        assert snapshot.json()['entities']['target']['banishment']['status'] == 'active'
    await db_session.refresh(combat)
    assert combat.grid_data == before


@pytest.mark.parametrize('invalid', ['missing', 'duplicate', 'many', 'range', 'plane', 'wall', 'blinded', 'invisible'])
async def test_admission_is_before_cost(client, db_session, fighter_battle, monkeypatch, invalid):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    if invalid == 'missing':
        body['target_id'] = None
    elif invalid in {'duplicate', 'many'}:
        body.update(target_id=None, target_ids=['target', 'target' if invalid == 'duplicate' else hero.id])
    elif invalid == 'range':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 19, 'y': 5}}
    elif invalid == 'plane':
        hero.class_resources = {**hero.class_resources, 'current_plane': 'ethereal'}
    elif invalid == 'wall':
        combat.grid_data = {'6_5': 'wall'}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    elif invalid == 'blinded':
        hero.conditions = ['blinded']
    else:
        state = deepcopy(session.game_state)
        state['enemies'][0]['conditions'] = ['invisible']
        session.game_state = state
    await db_session.commit()
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 400, first.text
    for obj in (hero, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == 2 and hero.concentration is None
    assert LEDGER_KEY not in combat.grid_data


async def test_upcast_mixed_saves_and_shared_concentration_end(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice):
    from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    state = deepcopy(session.game_state)
    state['enemies'].append({**deepcopy(state['enemies'][0]), 'id': 'second', 'name': 'Second'})
    state['enemies'][0]['class_resources'] = {'native_plane': 'astral'}
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 7, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[2, 20])
    body.update(spell_level=5, target_id=None, target_ids=['target', 'second'])
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    for obj in (hero, session, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['5th'] == 1
    assert 'target' not in combat.entity_positions and 'second' in combat.entity_positions
    assert not session.game_state['enemies'][0]['conditions']  # Foreign native remains capable, but absent.
    assert 'astral' not in str(first.json())
    hero.concentration = None
    updates = await clear_concentration_effects_for_caster(db_session, session, hero.id, spell_name='驱逐术',
        characters=[hero], enemies=session.game_state['enemies'])
    assert updates[-1]['banishment'] is None
    await db_session.commit()
    for obj in (hero, session, combat):
        await db_session.refresh(obj)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert 'banishment' not in session.game_state['enemies'][0]['class_resources']


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_command_turn_clock_and_absent_ai_skip(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, combat_turn_intent, native):
    from services import ai_combat_agent
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    state = deepcopy(session.game_state)
    state['enemies'][0]['class_resources'] = {'native_plane': native}
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[2])
    cast = await client.post(url+'/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    forbidden = AsyncMock(side_effect=AssertionError('absent creature cannot request a model action'))
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', forbidden)
    skipped = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': '1:1:target', 'request_id': str(uuid4())})
    assert skipped.status_code == 200, skipped.text
    assert not forbidden.called
    # Advance real turns so the shared world clock remains continuous too.
    # Directly jumping only round_number leaves the world clock at round two.
    for round_number in range(2, 11):
        ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
        assert ended.status_code == 200, ended.text
        if round_number < 10:
            skipped = await client.post(url+'/ai-turn', headers=headers,
                json={'expected_turn_token': f'{round_number}:1:target', 'request_id': str(uuid4())})
            assert skipped.status_code == 200, skipped.text
    assert not forbidden.called
    expired = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': '10:1:target', 'request_id': str(uuid4())})
    assert expired.status_code == 200, expired.text
    for obj in (hero, session, combat):
        await db_session.refresh(obj)
    assert hero.concentration is None and session.game_state['enemies'][0]['hp_current'] == 1000
    assert ('target' in combat.entity_positions) == (native == 'material')


@pytest.mark.parametrize('after_commit', [False, True])
async def test_fault_retry_preserves_atomic_lifecycle(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, after_commit):
    from api.combat import spell_rolls
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[2, 2])
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    body = {'pending_spell_id': prepared.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('banishment response lost')
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='banishment response lost'):
        await client.post(url+'/spell-confirm', headers=headers, json=body)
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', original)
    for obj in (hero, session, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == (1 if after_commit else 2)
    assert ('target' not in combat.entity_positions) is after_commit
    retry = await client.post(url+'/spell-confirm', headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots['4th'] == 1 and len(combat.grid_data[LEDGER_KEY]['casts']) == 1


async def test_two_human_saves_private_refresh_and_original_receipt(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice):
    from api.auth import create_token
    from models import Character, User, SessionMember
    session, caster, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    db_session.add(SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id, role='host'))
    defenders, owners = [], []
    for index in range(2):
        guest = User(id=f'banish-guest-{index}', username=f'banish-guest-{index}', password_hash='unused')
        defender = Character(id=f'banish-defender-{index}', user_id=guest.id, session_id=session.id, is_player=True,
            name=f'Defender {index}', char_class='Fighter', race='Human', level=9, hp_current=50,
            ability_scores={**caster.ability_scores, 'cha': 10}, derived={'hp_max': 50},
            class_resources={'indomitable_remaining': 1}, conditions=[], condition_durations={})
        db_session.add_all([guest, defender, SessionMember(session_id=session.id, user_id=guest.id,
            character_id=defender.id, role='player')])
        combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 7+index, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': defender.id, 'name': defender.name}]
        defenders.append(defender)
        owners.append({'Authorization': f'Bearer {create_token(guest.id, guest.username)}'})
    await db_session.commit()
    combat_server_dice(d20=[2, 3, 20])
    body.update(spell_level=5, target_id=None, target_ids=[d.id for d in defenders])
    waiting = await client.post(url+'/spell', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert waiting.json()['reaction_prompt'] is None
    for index, kind in enumerate(['decline', 'indomitable']):
        snapshot = (await client.get(url, headers=owners[index])).json()
        prompt = snapshot['turn_states'][defenders[index].id]['pending_indomitable']
        hidden = (await client.get(url, headers=headers)).json()
        assert 'pending_indomitable' not in hidden['turn_states'].get(defenders[index].id, {})
        answer = {'character_id': defenders[index].id, 'reaction_type': kind,
            'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id']}
        forbidden = await client.post(url+'/reaction', headers=headers, json=answer)
        assert forbidden.status_code == 403
        chosen = await client.post(url+'/reaction', headers=owners[index], json=answer)
        assert chosen.status_code == 200, chosen.text
        assert (await client.post(url+'/reaction', headers=owners[index], json=answer)).json() == chosen.json()
        await db_session.refresh(combat)
        if index == 0:
            assert all(d.id in combat.entity_positions for d in defenders)  # No partial effects before all choices.
    for obj in (caster, combat, *defenders):
        await db_session.refresh(obj)
    assert caster.spell_slots['5th'] == 1
    assert defenders[0].id not in combat.entity_positions and defenders[1].id in combat.entity_positions
    assert [d.class_resources['indomitable_remaining'] for d in defenders] == [1, 0]
    assert [d.hp_current for d in defenders] == [50, 50]
    final = await client.post(url+'/spell', headers=headers, json=body)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert 'banishment_results' in str(final.json())


@pytest.mark.parametrize('choice', ['decline', 'indomitable'])
async def test_enemy_ai_resumes_original_spell_without_second_decision(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, choice):
    from services import ai_combat_agent
    session, hero, combat, headers = fighter_battle
    url, _ = await setup(db_session, fighter_battle, monkeypatch)
    hero.char_class, hero.level = 'Fighter', 9
    hero.class_resources = {'indomitable_remaining': 1}
    hero.ability_scores = {**hero.ability_scores, 'cha': 10}
    state = deepcopy(session.game_state)
    state['enemies'][0].update(known_spells=['驱逐术'], spell_slots={'4th': 2},
        equipment={'gear': ['Component Pouch']},
        derived={**state['enemies'][0]['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 4}})
    session.game_state = state
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '驱逐术',
        'spell_level': 4, 'target_id': hero.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    combat_server_dice(d20=[2, 20])
    body = {'expected_turn_token': '1:0:target', 'request_id': str(uuid4())}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][hero.id]['pending_indomitable']
    answer = {'character_id': hero.id, 'reaction_type': choice, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    chosen = await client.post(url+'/reaction', headers=headers, json=answer)
    assert chosen.status_code == 200, chosen.text
    assert 'condition_sources' not in chosen.text
    assert '_concentration_instance' not in chosen.text
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert (hero.id in combat.entity_positions) == (choice == 'indomitable')
    assert session.game_state['enemies'][0]['spell_slots']['4th'] == 1
    assert decision.call_count == 1
    replay = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert replay.status_code == 409 and 'stale' in replay.text
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == chosen.json()
    assert decision.call_count == 1


async def test_ready_release_keeps_concentration_and_release_clock(client, db_session, shield_battle,
        monkeypatch, combat_turn_intent, combat_server_dice):
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    url, _ = await setup(db_session, shield_battle, monkeypatch)
    ward.class_resources = {}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[2])
    ready = await client.post(url+'/ready-action', headers=headers, json={'entity_id': caster.id,
        'action_type': 'spell', 'target_id': ward.id, 'trigger': 'target_moves',
        'spell_name': '驱逐术', 'spell_level': 4, 'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    body = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    released = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert released.status_code == 200, released.text
    for obj in (caster, ward, combat):
        await db_session.refresh(obj)
    assert ward.id not in combat.entity_positions and 'incapacitated' in ward.conditions
    assert caster.spell_slots['4th'] == 1 and caster.concentration == '驱逐术'
    record = next(iter(combat.grid_data[LEDGER_KEY]['casts'].values()))
    assert record['start']['anchor_id'] == ward.id
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == released.json()


@pytest.mark.parametrize('full', [False, True])
async def test_paid_banishment_survives_exit_until_explicit_end(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice, full):
    from models import CombatState
    from sqlalchemy import select
    from services.banishment_continuation_service import records
    from services.long_casting_clock_service import world_tick
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[2])
    assert (await client.post(url+'/spell', headers=headers, json=body)).status_code == 200
    await db_session.refresh(combat)
    original_cast, = deepcopy(combat.grid_data[LEDGER_KEY]['casts']).values()
    combat_id = combat.id
    if full:
        await db_session.refresh(combat)
        combat.entity_positions = {f'occupied-{x}-{y}': {'x': x, 'y': y} for x in range(20) for y in range(12)}
        await db_session.commit()
    exit_body = {'combat_id': combat_id, 'request_id': str(uuid4())}
    ended = await client.post(url+'/end', headers=headers, json=exit_body)
    assert ended.status_code == 200, ended.text
    for obj in (session, hero):
        await db_session.refresh(obj)
    assert hero.concentration == '驱逐术' and hero.spell_slots['4th'] == 1
    saved = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert not session.combat_active and saved is None
    row, = records(session)['casts'].values()
    assert row['phase'] == 'active' and row['combat_id'] == combat_id
    assert row['cast']['concentration_instance_id'] == original_cast['concentration_instance_id']
    assert row['cast']['targets']['target']['origin'] == original_cast['targets']['target']['origin']
    assert row['clock'] == {'last_world_tick': 1, 'remaining_rounds': 9}
    returns_url = f'/game/sessions/{session.id}/banishment-returns'
    view = await client.get(returns_url+'/'+hero.id, headers=headers)
    assert view.status_code == 200, view.text
    end_body = {'character_id': hero.id, 'return_id': view.json()['concentrations'][0]['id'],
        'operation': 'end_concentration', 'request_id': str(uuid4())}
    stopped = await client.post(returns_url, headers=headers, json=end_body)
    assert stopped.status_code == 200, stopped.text
    for obj in (session, hero):
        await db_session.refresh(obj)
    row, = records(session)['casts'].values()
    target = row['cast']['targets']['target']
    assert hero.concentration is None and hero.spell_slots['4th'] == 1
    assert world_tick(session) == 1
    assert row['phase'] == ('return_pending' if full else 'finished')
    assert target['status'] == ('return_pending' if full else 'returned')
    if full:
        assert target['world_return_reason'] == 'no_space'
    else:
        assert target['returned_position'] == original_cast['targets']['target']['origin']
    assert records(session)['actors']['target']['actor']['hp_current'] == 1000
    settled = deepcopy((session.game_state, hero.spell_slots, hero.class_resources))
    assert (await client.post(url+'/end', headers=headers, json=exit_body)).json() == ended.json()
    assert (await client.post(returns_url, headers=headers, json=end_body)).json() == stopped.json()
    for obj in (session, hero):
        await db_session.refresh(obj)
    assert (session.game_state, hero.spell_slots, hero.class_resources) == settled


async def test_replacement_concentration_and_self_banishment(client, db_session, fighter_battle,
        monkeypatch, combat_server_dice):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[2])
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    combat.turn_states = {}
    await db_session.commit()
    body.update(request_id=str(uuid4()), target_id=hero.id)
    second = await client.post(url+'/spell', headers=headers, json=body)
    assert second.status_code == 200, second.text
    for obj in (hero, session, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == 0 and hero.concentration is None
    assert set(combat.entity_positions) == {hero.id, 'target'}
    assert 'incapacitated' not in hero.conditions
    assert all(t['status'] == 'returned' for c in combat.grid_data[LEDGER_KEY]['casts'].values() for t in c['targets'].values())


async def test_confirmation_revalidates_before_payment(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 19, 'y': 5}}
    await db_session.commit()
    cancelled = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert cancelled.status_code == 200 and cancelled.json()['cancelled'], cancelled.text
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 2 and hero.concentration is None
