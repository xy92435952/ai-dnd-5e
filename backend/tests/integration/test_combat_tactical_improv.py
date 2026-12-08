"""NG-M4 through the native combat and gameplay HTTP boundaries."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.combat_enemy_damage_service import enemy_target_state
from services.combat_hazard_service import apply_hazard_damage_to_enemy
from services.combat_parley_service import parley_dc
from services.combat_prop_service import initialize_combat_props
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle
from tests.integration.test_authoritative_combat_spells import spell_battle
from tests.integration.test_fire_bolt_145 import cast as cast_fire_bolt, configure as configure_fire_bolt
from tests.integration.test_combat_text_commands import declaration

pytestmark = pytest.mark.integration


def envelope(battle, **action):
    _, _, _, intent, _ = battle
    return {key: intent[key] for key in ('combat_id', 'expected_turn_token', 'entity_id')} | {
        'request_id': str(uuid4()), **action}


def path(battle, suffix=''):
    return f'/game/combat/{battle[0].id}{suffix}'


async def field(db, battle, kind, *, x=6, y=5, hp_max=None):
    session, combat, _, intent, _ = battle
    state = deepcopy(session.game_state)
    state['enemies'][0].update(name='哥布林', type='humanoid', languages=['Common'])
    session.game_state = state
    combat.entity_positions = {intent['entity_id']: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}
    prop = dict(id='fixture-prop', kind=kind, x=x, y=y)
    if hp_max:
        prop['hp_max'] = hp_max
    combat.grid_data = initialize_combat_props({'interactive_props': [prop]}, combat.entity_positions)
    await db.commit()
    return combat.grid_data['interactive_props'][0]


@pytest.mark.parametrize(('kind', 'interaction', 'state', 'terrain', 'rolls'), [
    ('brazier', 'trigger', 'triggered', 'hazard', ['2d6']),
    ('brazier', 'attack', 'destroyed', 'hazard', ['1d6']),
    ('chandelier', 'trigger', 'triggered', 'difficult', ['2d8', '1d6']),
    ('chandelier', 'attack', 'destroyed', 'difficult', ['2d8', '1d6']),
    ('oil_barrel', 'trigger', 'triggered', 'hazard', ['3d6']),
    ('oil_barrel', 'attack', 'spilled', 'difficult', []),
    ('barricade', 'trigger', 'destroyed', 'difficult', ['1d8']),
    ('barricade', 'attack', 'destroyed', 'difficult', []),
    ('alarm_bell', 'sabotage', 'disabled', None, []),
    ('alarm_bell', 'trigger', 'triggered', None, []),
])
async def test_prop_settlement_is_authoritative_and_retryable(client, db_session, battle, monkeypatch,
        kind, interaction, state, terrain, rolls):
    session, combat, headers, intent, _ = battle
    before = await field(db_session, battle, kind, hp_max=1)
    initial = await client.get(path(battle), headers=headers)
    assert initial.status_code == 200, initial.text
    assert initial.json()['interactive_props'][0]['id'] == before['id']
    if kind == 'barricade':
        assert initial.json()['grid_data']['6_5']['terrain'] == 'half_cover'
    d20s = iter([19, *([1] * 12)])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(d20s) if high == 20 else high)
    body = envelope(battle, prop_id=before['id'], interaction=interaction, direction='e')
    result = await client.post(path(battle, '/prop-interact'), headers=headers, json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data['prop']['state'] == state
    assert [entry['formula'] for entry in data['dice_result'].get('shared_damage_rolls', [])] == rolls
    assert (await client.post(path(battle, '/prop-interact'), headers=headers, json=body)).json() == data
    assert (await client.post(path(battle, '/prop-interact'), headers=headers,
        json={**body, 'direction': 'n'})).status_code == 409
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states[intent['entity_id']]['action_used'] is True
    assert session.combat_revision == data['combat_revision'] == 1
    chronicle = await client.get(f'/game/sessions/{session.id}/chronicle', headers=headers)
    assert chronicle.status_code == 200, chronicle.text
    assert chronicle.json()['stats']['props_triggered'] == 1
    assert any(row['kind'] == 'prop' for row in chronicle.json()['highlights'])
    if terrain:
        coords = '7_5' if kind == 'brazier' and interaction == 'trigger' else '6_5'
        assert combat.grid_data[coords]['terrain'] == terrain
    if kind == 'alarm_bell':
        assert bool(session.game_state.get('alarm_rung')) == (interaction == 'trigger')
        assert bool(session.game_state['enemies'][0].get('alarm_distraction')) == (interaction == 'trigger')
    if kind == 'chandelier':
        assert 'prone' in session.game_state['enemies'][0]['conditions']
    invalid = await client.post(path(battle, '/prop-interact'), headers=headers,
        json={**body, 'request_id': str(uuid4())})
    assert invalid.status_code == 400, invalid.text


async def test_snapshot_reports_prop_weapon_limits_using_the_server_equipment_choice(client, db_session, battle):
    _, _, headers, intent, _ = battle
    actor = await db_session.get(Character, intent['entity_id'])
    actor.equipment = {'weapons': [
        {'name': 'Glaive', 'equipped': True},
        {'name': 'Longbow', 'equipped': True, 'ammo': 0},
        {'name': 'Dagger', 'equipped': True},
    ]}
    await db_session.commit()

    async def ranges():
        response = await client.get(path(battle), headers=headers)
        assert response.status_code == 200, response.text
        return response.json()['entities'][intent['entity_id']]['derived']['prop_attack_ranges']

    assert await ranges() == {'melee_reach_ft': 10, 'ranged_max_ft': 60}
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0}]}
    await db_session.commit()
    assert await ranges() == {'melee_reach_ft': 5, 'ranged_max_ft': None}
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 1}]}
    await db_session.commit()
    assert await ranges() == {'melee_reach_ft': 5, 'ranged_max_ft': 600}


async def test_range_and_actor_guard(client, db_session, battle):
    _, _, headers, _, _ = battle
    prop = await field(db_session, battle, 'chandelier', x=10)
    body = envelope(battle, prop_id=prop['id'], interaction='trigger')
    for data, status in [(body, 400), ({**body, 'entity_id': 'target'}, 403),
                         ({**body, 'expected_turn_token': 'old'}, 409), ({**body, 'damage_dice': [20]}, 422)]:
        result = await client.post(path(battle, '/prop-interact'), headers=headers, json=data)
        assert result.status_code == status, result.text


@pytest.mark.parametrize('at_damage', [True, False])
async def test_nonlethal_enemy_survives_then_fire_can_kill(client, db_session, battle, at_damage):
    session, combat, headers, intent, _ = battle
    state = deepcopy(session.game_state)
    state['enemies'][0].update(hp_current=1, concentration='Bless')
    state['enemies'].append({'id': 'witness', 'name': 'Watch', 'hp_current': 10})
    session.game_state = state
    await db_session.commit()
    attack = await client.post(path(battle, '/attack-roll'), headers=headers,
        json={**intent, 'non_lethal': not at_damage})
    assert attack.status_code == 200 and attack.json()['hit'], attack.text
    await db_session.refresh(combat)
    if not at_damage:
        assert combat.turn_states[intent['entity_id']]['pending_attack']['non_lethal'] is True
    body = {'pending_attack_id': attack.json()['pending_attack_id'], 'non_lethal': at_damage}
    hit = await client.post(path(battle, '/damage-roll'), headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    assert hit.json()['target_state']['life_state'] == 'unconscious'
    assert (await client.post(path(battle, '/damage-roll'), headers=headers, json=body)).json() == hit.json()
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 0 and enemy['dead'] is False
    assert {'unconscious', 'prone'}.issubset(enemy['conditions']) and not enemy.get('concentration')
    apply_hazard_damage_to_enemy(enemy, {'damage': 4, 'damage_type': 'fire'})
    assert enemy['dead'] is True and enemy_target_state(enemy)['life_state'] == 'dead'


async def test_ranged_declaration_is_rejected(client, battle):
    _, _, headers, intent, calls = battle
    result = await client.post(path(battle, '/attack-roll'), headers=headers,
        json={**intent, 'action_type': 'ranged', 'non_lethal': True})
    assert result.status_code == 400 and calls == [], result.text


def test_morale_breakdown_uses_health_and_battle_pressure():
    target = {'hp_current': 20, 'hp_max': 20, 'cr': 4, 'ability_scores': {'wis': 14}}
    assert parley_dc(target, [target], 1) == (20, dict(base=12, wisdom=2, challenge=2, injury=0, pressure=0, resolve=4))
    hurt = {**target, 'hp_current': 8}
    assert parley_dc(hurt, [hurt], 1)[0] == 13
    badly_hurt = {**target, 'hp_current': 3}
    assert parley_dc(badly_hurt, [badly_hurt, {'hp_current': 0, 'life_state': 'unconscious'}], 1)[0] == 9


@pytest.mark.parametrize('creature_type', ['undead', 'construct', 'humanoid'])
async def test_parley_refusal_or_victory_retains_survivors(client, db_session, battle, monkeypatch, creature_type):
    session, _, headers, _, _ = battle
    state = deepcopy(session.game_state)
    state['enemies'][0].update(type=creature_type, hp_current=4, hp_max=20, concentration='Bless')
    state['enemies'].append({'id': 'captive', 'name': '守卫', 'hp_current': 0, 'dead': False,
        'life_state': 'unconscious', 'conditions': ['unconscious', 'prone']})
    session.game_state = state
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: high)
    body = envelope(battle, approach='persuade', target_id='target', argument='你们可以活着离开。')
    result = await client.post(path(battle, '/parley'), headers=headers, json=body)
    if creature_type != 'humanoid':
        assert result.status_code == 400, result.text
        await db_session.refresh(session)
        assert session.combat_revision == 0 and session.combat_active
        return
    assert result.status_code == 200, result.text
    data = result.json()
    assert data['combat_over'] and data['outcome'] == 'victory'
    assert data['dice_result']['dc_breakdown']['injury'] == -5
    assert (await client.post(path(battle, '/parley'), headers=headers, json=body)).json() == data
    await db_session.refresh(session)
    record = session.game_state['last_encounter_result']
    world = read_gameplay_state(session).world.entities
    assert record['reason'] == 'mixed_subdue' and record['captive_names'] == ['守卫']
    assert record['surrendered_names'] == ['Target'] and session.game_state['previous_encounter']['outcome'] == 'victory'
    assert world['target'].state == {'hp': 4, 'hp_current': 4, 'dead': False, 'life_state': 'surrendered'}
    assert world['captive'].state['life_state'] == 'unconscious'
    assert not session.game_state['enemies'][0].get('concentration')
    assert session.combat_revision == 1 and session.session_revision == 1
    assert session.game_state['chronicle_encounters'][record['combat_id']]['outcome'] == 'victory'
    chronicle = await client.get(f'/game/sessions/{session.id}/chronicle', headers=headers)
    assert chronicle.status_code == 200, chronicle.text
    assert chronicle.json()['header']['combat_victories'] == 1
    assert chronicle.json()['stats']['enemies_subdued'] == 2
    assert chronicle.json()['stats']['nat20_count'] == 1
    assert chronicle.json()['highlights'][-1]['kind'] == 'parley'


async def test_surrendered_enemy_is_skipped_while_another_enemy_remains(client, db_session, battle, monkeypatch):
    session, combat, headers, _, _ = battle
    state = deepcopy(session.game_state)
    state['enemies'][0].update(life_state='surrendered', surrendered=True)
    state['enemies'].append({'id': 'foe', 'name': '守卫', 'hp_current': 10})
    session.game_state = state
    combat.current_turn_index = 1
    combat.turn_order = [*combat.turn_order, {'character_id': 'foe', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'foe': {'x': 8, 'y': 6}}
    await db_session.commit()
    decision = AsyncMock(side_effect=AssertionError('surrendered creatures do not make AI decisions'))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    response = await client.post(path(battle, '/ai-turn'), headers=headers)
    assert response.status_code == 200, response.text
    assert '投降' in response.json()['narration'] and not response.json()['combat_over']
    decision.assert_not_awaited()
    await db_session.refresh(combat)
    assert combat.current_turn_index == 2


@pytest.mark.parametrize('spilled', [False, True])
async def test_fire_bolt_ignites_intact_or_spilled_oil_once(client, db_session, spell_battle, monkeypatch, spilled):
    await configure_fire_bolt(db_session, spell_battle)
    session, caster, combat, headers, _ = spell_battle
    grid = initialize_combat_props({'interactive_props': [
        {'id': 'barrel', 'kind': 'oil_barrel', 'x': 8, 'y': 4}
    ]}, combat.entity_positions)
    if spilled:
        grid['interactive_props'][0].update(state='spilled', hp_current=0)
    combat.grid_data = grid
    await db_session.commit()
    rolls = []
    def rolled(low, high):
        rolls.append(high)
        return 18 if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rolled)
    url, confirm, result = await cast_fire_bolt(client, spell_battle, target='barrel')
    data = result.json()
    assert data['target_state']['burning'] is True
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.grid_data['interactive_props'][0]['state'] == 'triggered'
    assert combat.grid_data['8_4']['damage_dice'] == '1d4'
    assert session.game_state['enemies'][0]['hp_current'] < 100
    count = len(rolls)
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == data
    assert len(rolls) == count and rolls.count(6) == 3


def test_authored_absent_props_receive_defaults_but_explicit_empty_stays_empty():
    from schemas.battlefield import AuthoredBattlefield
    positions = {'hero': {'x': 2, 'y': 3}, 'foe': {'x': 4, 'y': 3}}
    implicit = AuthoredBattlefield.model_validate({'theme': 'mine'}).model_dump()
    explicit = AuthoredBattlefield.model_validate({'theme': 'mine', 'props': []}).model_dump()
    assert 'props' not in implicit and explicit['props'] == []
    grid = {'_battlefield_theme': 'mine', '5_3': 'wall', '7_4': 'objective'}
    defaults = initialize_combat_props(grid, positions, reserved_cells=[(5, 4)])['interactive_props']
    assert [row['kind'] for row in defaults] == ['oil_barrel', 'barricade']
    assert {(row['x'], row['y']) for row in defaults}.isdisjoint({(2, 3), (4, 3), (5, 3), (5, 4), (7, 4)})
    assert initialize_combat_props({**grid, 'interactive_props': []}, positions)['interactive_props'] == []
    for forbidden in ('wall', 'drop'):
        cell = {'terrain': forbidden, 'x': 1, 'y': 1, 'label': forbidden,
                **({'fall_from_z_ft': 10, 'landing_z_ft': 0} if forbidden == 'drop' else {})}
        with pytest.raises(ValueError):
            AuthoredBattlefield.model_validate({'cells': [cell], 'props': [{'kind': 'brazier', 'x': 1, 'y': 1}]})


@pytest.mark.parametrize(('phrase', 'expected'), [('踢翻火盆', 'prop'), ('打晕哥布林', 'unconscious'),
    ('劝他放下武器投降', 'surrendered')])
async def test_native_text_routes_standard_intents_without_llm(client, db_session, battle, monkeypatch, phrase, expected):
    session, combat, headers, intent, _ = battle
    await field(db_session, battle, 'brazier', x=7 if expected == 'prop' else 8)
    state = deepcopy(session.game_state)
    state['enemies'][0].update(hp_current=3 if expected != 'prop' else 50, hp_max=60)
    session.game_state = state
    if expected == 'unconscious':
        combat.entity_positions = {intent['entity_id']: {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5}}
    await db_session.commit()
    monkeypatch.setattr('services.input_guard.classify_player_input', AsyncMock(return_value={'verdict': 'allowed'}))
    llm = AsyncMock(side_effect=AssertionError('standard action cannot reach the model'))
    monkeypatch.setattr('services.action_parser._parse_with_llm', llm)
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: high)
    request = declaration(battle, phrase)
    first = await client.post('/game/action', headers=headers, json=request)
    assert first.status_code == 200, first.text
    assert (await client.post('/game/action', headers=headers, json=request)).json() == first.json()
    await db_session.refresh(session)
    if expected == 'prop':
        await db_session.refresh(combat)
        assert combat.grid_data['interactive_props'][0]['state'] == 'triggered'
        pos = combat.entity_positions[intent['entity_id']]
        assert max(abs(pos['x'] - 7), abs(pos['y'] - 5)) == 1
    else:
        assert session.game_state['enemies'][0]['life_state'] == expected
    assert session.combat_revision == 1
    llm.assert_not_awaited()
