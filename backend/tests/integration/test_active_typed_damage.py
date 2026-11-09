"""The real two-step attack rolls riders raw, then defends each complete damage type."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from tests.absorb_elements_helpers import prime_absorb_rider
from models import Character, GameLog
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, hero, kind, scenario):
    session, combat, headers, body, _ = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 5
    hero.ability_scores = dict(str=14, dex=12, con=14, int=14, wis=10, cha=10)
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, 'Eldritch Knight')
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.class_resources = {}
    hero.concentration = "Hunter's Mark" if scenario in {'hunter', 'condition'} else 'Divine Favor' if scenario == 'favor_absorb' else 'Hex'
    defenses = {'resistances': ['slashing'], 'immunities': [], 'vulnerabilities': []}
    conditions = ['hunters_marked'] if scenario in {'hunter', 'condition'} else ['hexed']
    if scenario == 'hex': defenses['vulnerabilities'] = ['necrotic']
    if scenario == 'condition': defenses['resistances'], conditions = [], ['hunters_marked', 'petrified']
    if scenario == 'cancel':
        defenses = {'immunities': ['slashing'], 'vulnerabilities': ['necrotic']}
    if scenario == 'immune': defenses = {'immunities': ['slashing', 'necrotic']}
    if scenario == 'favor_absorb':
        defenses['resistances'] = ['挥砍', 'radiant']
        prime_absorb_rider(hero, combat, '光耀')
    target = None
    if kind == 'character':
        target = Character(id=str(uuid4()), session_id=session.id, name='Training target', is_player=False,
            race='Human', char_class='Fighter', level=3, hp_current=100, ability_scores=deepcopy(hero.ability_scores),
            derived={**calc_derived('Fighter', 3, hero.ability_scores), 'hp_max': 100, 'ac': 10, **defenses},
            conditions=conditions, equipment={}, class_resources={'temporary_hp': 2})
        db.add(target)
        await db.flush()
        set_character_control(session, target, user_id=session.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [target.id]}
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 6, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name}]
        body = {**body, 'target_id': target.id}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(**defenses, conditions=conditions)
        session.game_state = {**session.game_state, 'enemies': enemies}
    if scenario != 'favor_absorb':
        condition = 'hunters_marked' if hero.concentration == "Hunter's Mark" else 'hexed'
        # Preserve the damage assertions with an explicitly owned saved mark.
        if target is not None:
            target.conditions = [value for value in target.conditions if value != condition]
            _apply_condition_to_character(target, condition, 600, caster_id=hero.id,
                spell_name=hero.concentration, is_concentration=True, spell_level=1)
        else:
            enemies[0]['conditions'] = [value for value in enemies[0]['conditions'] if value != condition]
            _apply_condition_to_enemy(enemies[0], condition, 600, caster_id=hero.id,
                spell_name=hero.concentration, is_concentration=True, spell_level=1)
            session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()
    return f'/game/combat/{session.id}', body, headers, target


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('critical', [False, True])
@pytest.mark.parametrize('scenario,ordinary,crit', [('hunter', 3, 6), ('hex', 7, 15),
    ('favor_absorb', 4, 9), ('condition', 3, 6), ('cancel', 6, 12), ('immune', 0, 0)])
async def test_complete_hit_groups_damage_before_rounding_and_persists_the_breakdown(client, db_session,
        battle, sample_character, combat_server_dice, monkeypatch, kind, critical, scenario, ordinary, crit):
    from api.combat import attack_rolls
    session, combat, _, _, _ = battle
    url, body, headers, target = await prepare(db_session, battle, sample_character, kind, scenario)
    # Petrification would itself force a melee critical; use ranged attacks for
    # that case so the separate ordinary/critical expectations remain explicit.
    if scenario == 'condition':
        sample_character.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 2}]}
        sample_character.ability_scores = {**sample_character.ability_scores, 'dex': 14}
        sample_character.derived = calc_derived('Fighter', 5, sample_character.ability_scores, 'Eldritch Knight')
        body = {**body, 'action_type': 'ranged'}
        combat.entity_positions = {**combat.entity_positions, body['target_id']: {'x': 9, 'y': 5}}
        await db_session.commit()
    combat_server_dice(d20=[20 if critical else 15], damage=[1, 3])
    attacked = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attacked.status_code == 200 and attacked.json()['hit'], attacked.text
    broadcast = AsyncMock()
    monkeypatch.setattr(attack_rolls, '_broadcast_combat', broadcast)
    damage_body = {'pending_attack_id': attacked.json()['pending_attack_id']}
    replies = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    expected = crit if critical else ordinary
    assert result['total_damage'] == result['damage_after_resistance'] == expected
    raw = (6 if critical else 3) * (3 if scenario == 'favor_absorb' else 2)
    assert result['raw_damage'] == result['damage_before_resistance'] == raw
    assert sum(item['damage'] for item in result['damage_components']) == raw
    assert result['resistance_applied']
    assert result['combat_revision'] == attacked.json()['combat_revision'] + 1
    components = result['damage_resolution_components']
    assert sum(item['damage_after_resistance'] for item in components) == expected
    if scenario == 'favor_absorb':
        assert len(result['damage_components']) == 3 and len(components) == 2
        assert components[1] == {'damage_type': 'radiant', 'damage_before_resistance': 12 if critical else 6,
            'damage_after_resistance': 6 if critical else 3, 'resistance_applied': True}
    if scenario == 'cancel':
        assert result['raw_damage'] == expected  # Opposite adjustments do not erase their evidence.
        assert set(result['resistance_sources']) == {'slashing', 'necrotic'}
    await db_session.refresh(sample_character)
    assert 'absorb_elements' not in sample_character.class_resources
    if target:
        await db_session.refresh(target)
        assert target.hp_current == 100 - max(0, expected - 2)
        assert target.class_resources.get('temporary_hp', 0) == max(0, 2 - expected)
    else:
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 100 - expected
    saved = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    damage_logs = [log for log in saved if (log.dice_result or {}).get('damage_resolution_components')]
    assert len(damage_logs) == 1 and damage_logs[0].dice_result['damage_components'] == result['damage_components']
    event = broadcast.await_args.args[2].model_dump()
    assert event['raw_damage'] == raw and event['damage_resolution_components'] == components
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == result


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_raw_riders_and_hp_commit_once_through_recovery(client, db_session, battle, sample_character,
        combat_server_dice, monkeypatch, stage):
    from api.combat import attack_rolls
    url, body, headers, target = await prepare(db_session, battle, sample_character, 'character', 'favor_absorb')
    combat_server_dice(d20=[15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    damage_body = {'pending_attack_id': hit.json()['pending_attack_id']}
    commit = attack_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if stage == 'after_commit': await commit(db, session, **kwargs)
        raise RuntimeError('typed damage commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='typed damage commit fault'):
        await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    await db_session.refresh(sample_character)
    await db_session.refresh(target)
    assert ('absorb_elements' in sample_character.class_resources) == (stage == 'before_commit')
    assert target.hp_current == (100 if stage == 'before_commit' else 98)
    combat_server_dice(damage=[1, 3])
    recovered = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()['total_damage'] == 4
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == recovered.json()
    await db_session.refresh(target)
    assert target.hp_current == 98


@pytest.mark.parametrize('critical', [False, True])
@pytest.mark.parametrize('source', ['sneak', 'maneuver'])
async def test_class_rider_stays_in_its_weapon_damage_group(client, db_session, battle, sample_character,
        combat_server_dice, critical, source):
    session, combat, _, _, _ = battle
    url, body, headers, target = await prepare(db_session, battle, sample_character, 'character',
        'hex' if source == 'sneak' else 'hunter')
    if source == 'sneak':
        sample_character.char_class, sample_character.subclass = 'Rogue', 'Thief'
        sample_character.derived = calc_derived('Rogue', 5, sample_character.ability_scores, 'Thief')
        sample_character.equipment = {'weapons': [{'name': 'Rapier', 'equipped': True}]}
        target.conditions = ['hexed', 'restrained']
        target.derived = {**target.derived, 'resistances': ['piercing']}
    else:
        sample_character.subclass = 'Battle Master'
        sample_character.derived = calc_derived('Fighter', 5, sample_character.ability_scores, 'Battle Master')
        sample_character.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['lunging']}
        body = {**body, 'maneuver': 'lunging'}
    await db_session.commit()
    combat_server_dice(d20=[20 if critical else 15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert damage.status_code == 200, damage.text
    result = damage.json()
    assert result['total_damage'] == ((24 if critical else 12) if source == 'sneak' else (9 if critical else 4))
    if source == 'sneak':
        assert result['sneak_attack_damage'] == (18 if critical else 9)
        assert result['damage_resolution_components'][0]['damage_before_resistance'] == (24 if critical else 12)
    else:
        assert result['maneuver_damage']['total'] == (6 if critical else 3)
        assert result['raw_damage'] == (18 if critical else 9)
    await db_session.refresh(sample_character)
    saved_resources = deepcopy(sample_character.class_resources)
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result
    await db_session.refresh(sample_character)
    assert sample_character.class_resources == saved_resources


async def test_character_rage_resistance_is_applied_once_to_weapon_and_mark(client, db_session, battle,
        sample_character, combat_server_dice):
    url, body, headers, target = await prepare(db_session, battle, sample_character, 'character', 'hunter')
    target.char_class, target.subclass = 'Barbarian', None
    target.class_resources = {'raging': True}
    target.derived = {**target.derived, 'resistances': ['slashing']}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    assert damage.json()['total_damage'] == 3
    await db_session.refresh(target)
    assert target.hp_current == 97


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_disappeared_target_cancels_damage_without_consuming_rider_or_switching_target(client, db_session,
        battle, sample_character, combat_server_dice, kind):
    session, combat, _, _, _ = battle
    url, body, headers, target = await prepare(db_session, battle, sample_character, kind, 'favor_absorb')
    combat_server_dice(d20=[15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    if target:
        await db_session.delete(target)
    else:
        await db_session.refresh(session)
        session.game_state = {**session.game_state, 'enemies': [{'id': 'other', 'name': 'Other', 'hp_current': 100}]}
    await db_session.commit()
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    response = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['resolution'] == 'interrupted' and result['total_damage'] == 0 and not result['damage_rolls']
    assert result['dice_result']['damage_rolled'] is False
    assert 'pending_attack' not in result['turn_state'] and result['turn_state']['attacks_made'] == 1
    await db_session.refresh(sample_character)
    await db_session.refresh(session)
    assert 'absorb_elements' in sample_character.class_resources
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result
