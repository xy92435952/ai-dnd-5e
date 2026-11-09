"""Real attacks use their caster's mark; saved damage never rechecks later sources.

Most source ledgers are trusted fixtures made through the ordinary condition
writer. The final cases additionally pay for the mark through the spell API.
"""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.combat_concentration_effect_service import _source_map
from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.dnd_rules import calc_derived
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration
MARKS = [('Hex', 'hexed'), ("Hunter's Mark", 'hunters_marked')]


def arm(actor):
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Champion', 5
    actor.ability_scores = dict(str=16, dex=12, con=14, int=12, wis=14, cha=16)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.derived = calc_derived('Fighter', 5, actor.ability_scores, 'Champion')
    actor.class_resources = {}


def mark(target, caster, spell, condition):
    caster.concentration = spell
    apply = _apply_condition_to_enemy if isinstance(target, dict) else _apply_condition_to_character
    apply(target, condition, 600, caster_id=caster.id, spell_name=spell,
          spell_level=1, is_concentration=True)


def fixed_dice(monkeypatch):
    from services import dnd_dice
    calls = []

    def roll(low, high):
        calls.append(high)
        return 15 if high == 20 else 4

    monkeypatch.setattr(dnd_dice.random, 'randint', roll)
    return calls


async def attack(client, url, headers, body, route):
    endpoint = '/action' if route == 'action' else '/attack-roll'
    command = {**body, 'action_type': 'melee', 'weapon_name': 'Longsword', 'request_id': str(uuid4())}
    if route == 'action':
        command.pop('action_type')
        command['action_text'] = 'attack'
    result = await client.post(url + endpoint, headers=headers, json=command)
    assert result.status_code == 200, result.text
    if route != 'action':
        assert result.json()['hit'], result.text
        endpoint, command = '/damage-roll', {'pending_attack_id': result.json()['pending_attack_id']}
        result = await client.post(url + endpoint, headers=headers, json=command)
        assert result.status_code == 200, result.text
    return result.json(), endpoint, command


async def other_caster(db, session, hero, label):
    caster = Character(id=str(uuid4()), session_id=session.id, name=label,
        race='Human', char_class='Warlock', level=2, hp_current=20,
        ability_scores=deepcopy(hero.ability_scores), derived={'hp_max': 20, 'ac': 10},
        is_player=False, conditions=[], class_resources={}, equipment={})
    db.add(caster)
    await db.flush()
    session.game_state = {**session.game_state,
        'companion_ids': [*(session.game_state.get('companion_ids') or []), caster.id]}
    return caster


@pytest.mark.parametrize('spell,condition', MARKS)
@pytest.mark.parametrize('route', ['action', 'two-step'])
async def test_two_casters_two_targets_cannot_borrow_the_other_mark(client, db_session,
        battle, sample_character, monkeypatch, spell, condition, route):
    session, combat, headers, body, _ = battle
    hero = sample_character
    arm(hero)
    peer = await other_caster(db_session, session, hero, 'Other marker')
    state = deepcopy(session.game_state)
    own = state['enemies'][0]
    other = {**deepcopy(own), 'id': 'other-target', 'name': 'Other target'}
    mark(own, hero, spell, condition)
    mark(other, peer, spell, condition)
    state['enemies'] = [own, other]
    session.game_state = state
    combat.turn_order = [*combat.turn_order, {'character_id': other['id'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, other['id']: {'x': 5, 'y': 6}}
    await db_session.commit()
    calls = fixed_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    for target_id, expected, expected_sides in [('other-target', 7, [20, 8]), ('target', 11, [20, 8, 6])]:
        before = len(calls)
        result, endpoint, request = await attack(client, url, headers, {**body, 'target_id': target_id}, route)
        assert calls[before:] == expected_sides
        await db_session.refresh(session)
        saved = deepcopy(session.game_state)
        target = next(item for item in saved['enemies'] if item['id'] == target_id)
        assert target['hp_current'] == 100 - expected
        assert len(_source_map(target)[condition]) == 1
        assert 'condition_instance_id' not in str(result) and '_sustained_damage_context' not in str(result)
        replay = await client.post(url + endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == result, replay.text
        await db_session.refresh(session)
        assert session.game_state == saved and calls[before:] == expected_sides


@pytest.mark.parametrize('spell,condition', MARKS)
@pytest.mark.parametrize('owner_order', ['first', 'second', 'third-party'])
async def test_same_target_keeps_each_casters_own_mark_without_lending_to_a_third(
        client, db_session, battle, sample_character, monkeypatch, spell, condition, owner_order):
    session, _, headers, body, _ = battle
    hero = sample_character
    arm(hero)
    hero.concentration = spell
    peer = await other_caster(db_session, session, hero, 'Marker B')
    outsider = await other_caster(db_session, session, hero, 'Marker C')
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    owners = [hero, peer] if owner_order == 'first' else [peer, hero] if owner_order == 'second' else [peer, outsider]
    for owner in owners:
        mark(target, owner, spell, condition)
    source_ids = [row['condition_instance_id'] for row in _source_map(target)[condition]]
    assert len(set(source_ids)) == 2
    session.game_state = state
    await db_session.commit()
    calls = fixed_dice(monkeypatch)
    owned = owner_order != 'third-party'
    result, endpoint, request = await attack(client, f'/game/combat/{session.id}', headers, body,
        'action' if owner_order == 'first' else 'two-step')
    assert calls == [20, 8] + ([6] if owned else [])
    await db_session.refresh(session)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100 - (11 if owned else 7)
    assert [row['condition_instance_id'] for row in _source_map(target)[condition]] == source_ids
    replay = await client.post(f'/game/combat/{session.id}' + endpoint, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    assert calls == [20, 8] + ([6] if owned else [])


@pytest.mark.parametrize('spell,condition', MARKS)
@pytest.mark.parametrize('initially_owned', [False, True])
async def test_saved_raw_damage_and_replay_ignore_later_mark_changes(client, db_session,
        damage_battle, monkeypatch, spell, condition, initially_owned):
    session, peer, combat, headers, ward, actor, body = damage_battle
    arm(actor)
    actor.concentration = spell
    ward.derived = {**ward.derived, 'resistances': []}
    # Two casters and two targets: another caster always owns the ward's mark.
    state = deepcopy(session.game_state)
    mark(ward if initially_owned else state['enemies'][0], actor, spell, condition)
    mark(ward, peer, spell, condition)
    session.game_state = state
    await db_session.commit()
    calls = fixed_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    waiting, endpoint, request = await attack(client, url, headers, body, 'two-step')
    expected = 11 if initially_owned else 7
    assert waiting['pending_damage'] and waiting['raw_damage'] == expected
    assert calls == [20, 8] + ([6] if initially_owned else [])
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert ward.hp_current == 30
    # Represent a later saved source mutation. Neither a new grant nor removal
    # is allowed to reroll or rewrite this already-paid raw damage frame.
    if initially_owned:
        actor.concentration = None
        ward.conditions, ward.condition_durations, ward.class_resources = [], {}, {}
    else:
        mark(ward, actor, spell, condition)
    await db_session.commit()
    saved_calls = list(calls)
    replay = await client.post(url + endpoint, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == waiting, replay.text
    prompt = waiting['reaction_prompt']
    answer = choice(ward, combat, prompt, 'decline')
    finished = await client.post(url + '/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json()['pending_save'], finished.text
    root = await client.post(url + endpoint, headers=headers, json=request)
    assert root.status_code == 200, root.text
    result = root.json()
    assert result['raw_damage'] == result['total_damage'] == expected
    assert result['damage_rolls'] == waiting['damage_rolls'] and calls == saved_calls
    assert '_sustained_damage_context' not in root.text and 'condition_instance_id' not in root.text
    await db_session.refresh(ward)
    assert ward.hp_current == 30 - expected
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == finished.json()
    assert (await client.post(url + endpoint, headers=headers, json=request)).json() == result
    await db_session.refresh(ward)
    assert ward.hp_current == 30 - expected and calls == saved_calls


@pytest.mark.parametrize('spell,condition,route', [(*MARKS[0], 'spell'), (*MARKS[1], 'spell-roll')])
async def test_paid_mark_then_attack_preserves_owner_and_single_payment(client, db_session,
        spell_battle, monkeypatch, spell, condition, route):
    session, hero, combat, headers, original = spell_battle
    arm(hero)
    hero.char_class, hero.subclass, hero.level = ('Warlock', 'Fiend', 2) if spell == 'Hex' else ('Ranger', 'Hunter', 5)
    hero.equipment['gear'] = ['Component Pouch']
    hero.derived = calc_derived(hero.char_class, hero.level, hero.ability_scores, hero.subclass)
    name = next(key for key, value in SPELL_REGISTRY.items() if value.get('name_en') == spell)
    hero.known_spells = hero.prepared_spells = [name]
    hero.spell_slots = {'1st': 2}
    await db_session.commit()
    calls = fixed_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    cast = {**original, 'spell_name': name, 'spell_level': 1, 'request_id': str(uuid4())}
    response = await client.post(url + '/' + route, headers=headers, json=cast)
    assert response.status_code == 200, response.text
    endpoint, request = '/' + route, cast
    if route == 'spell-roll':
        endpoint, request = '/spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
        response = await client.post(url + endpoint, headers=headers, json=request)
        assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    rows = _source_map(session.game_state['enemies'][0])[condition]
    assert len(rows) == 1 and rows[0]['caster_id'] == hero.id
    assert hero.spell_slots == {'1st': 1}
    assert (await client.post(url + endpoint, headers=headers, json=request)).json() == response.json()
    assert calls == []
    result, damage_endpoint, damage_request = await attack(client, url, headers, {
        'entity_id': hero.id, 'target_id': 'target', 'combat_id': combat.id,
        'expected_turn_token': f'1:0:{hero.id}'}, 'two-step')
    assert result['total_damage'] == 11 and calls == [20, 8, 6]
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots == {'1st': 1} and session.game_state['enemies'][0]['hp_current'] == 89
    assert (await client.post(url + damage_endpoint, headers=headers, json=damage_request)).json() == result
    assert calls == [20, 8, 6]
