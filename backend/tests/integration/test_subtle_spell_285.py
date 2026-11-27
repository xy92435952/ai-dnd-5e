
"""Native ordinary Subtle Spell uses true components and exact saved costs."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def configure(db, battle, *, points=7, learned=True, conditions=(), shield=False):
    session, caster, combat, _, request = battle
    caster.char_class, caster.subclass = 'Sorcerer', 'Draconic Bloodline'
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores, caster.subclass)
    caster.class_resources = {'metamagic_known': ['subtle', 'quickened'] if learned else ['quickened', 'extended'],
        'sorcery_points': points}
    caster.known_spells, caster.prepared_spells = ['Magic Missile', 'Burning Hands', 'Scorching Ray'], []
    caster.cantrips = ['Fire Bolt']
    caster.conditions = list(conditions)
    caster.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}],
        'gear': [{'name': 'Torch', 'held': True}]}
    enemies = deepcopy(session.game_state['enemies'])
    if shield:
        enemy = enemies[0]
        enemy['known_spells'].append('Shield')
        enemy['prepared_spells'].append('Shield')
        enemy['spell_slots']['1st'] = 1
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()
    return {**request, 'metamagic': 'subtle'}


async def state(db, battle):
    session, caster, combat, _, _ = battle
    for row in (session, caster, combat):
        await db.refresh(row)
    enemy = session.game_state['enemies'][0]
    turn = get_turn_state(combat, caster.id)
    return (caster.spell_slots, caster.class_resources['sorcery_points'], enemy['spell_slots'],
        enemy['hp_current'], bool(turn.get('action_used')), bool(turn.get('bonus_action_used')),
        bool(read_gameplay_state(session).adjudication.instant_counter_windows))


@pytest.mark.parametrize('direct', [False, True], ids=['two-step', 'direct'])
@pytest.mark.parametrize('mode', ['ordinary', 'quiet', 'silenced', 'shield'])
async def test_subtle_missiles_and_ordinary_counterspell(client, db_session, counter_battle,
        combat_server_dice, direct, mode):
    session, caster, _, headers, _ = counter_battle
    spells = await configure(db_session, counter_battle, conditions=['silenced'] if mode == 'silenced' else [],
        shield=mode == 'shield')
    if mode == 'ordinary':
        # Ordinary components are available in the recognition control.
        caster.equipment = {}
        spells.pop('metamagic')
        await db_session.commit()
    url = f'/game/combat/{session.id}'
    original = await state(db_session, counter_battle)
    combat_server_dice(damage=[3])
    if direct:
        path, payment = '/spell', spells
    else:
        proposal = await client.post(url + '/spell-roll', headers=headers, json=spells)
        assert proposal.status_code == 200, proposal.text
        assert await state(db_session, counter_battle) == original
        refreshed = (await client.get(url, headers=headers)).json()
        pending = refreshed['turn_states'][caster.id]['pending_spell']
        assert pending.get('metamagic') == spells.get('metamagic')
        path, payment = '/spell-confirm', {'pending_spell_id': proposal.json()['pending_spell_id']}
    response, repeated = await asyncio.gather(*(client.post(url + path, headers=headers, json=payment) for _ in range(2)))
    assert response.status_code == repeated.status_code == 200, (response.text, repeated.text)
    result = response.json()
    assert result == repeated.json()
    assert not result['pending_save'] and not result.get('pending_counterspell')
    expected_damage = 0 if mode in {'ordinary', 'shield'} else 12
    assert result['damage'] == expected_damage
    slots, sorcery, enemy_slots, hp, action, bonus, pending_counter = await state(db_session, counter_battle)
    assert slots == {**original[0], '1st': 2} and sorcery == (7 if mode == 'ordinary' else 6)
    assert enemy_slots['3rd'] == (1 if mode == 'ordinary' else 2)
    assert hp == 100 - expected_damage and action and not bonus and not pending_counter
    details = result.get('dice_result') or {}
    assert bool(details.get('counterspelled')) == (mode == 'ordinary')
    if mode == 'shield':
        assert enemy_slots['1st'] == 0 and 'shield_spell' in session.game_state['enemies'][0]['conditions']


@pytest.mark.parametrize('spell_name,level,rolls', [('Fire Bolt', 0, 1), ('Scorching Ray', 2, 3)])
async def test_subtle_spell_attacks_keep_original_hit_and_charge_no_extra_point(client, db_session,
        counter_battle, combat_server_dice, spell_name, level, rolls):
    session, _, _, headers, _ = counter_battle
    body = await configure(db_session, counter_battle, conditions=['silenced'])
    body.update(spell_name=spell_name, spell_level=level,
        target_ids=['target'] * rolls)
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15] * rolls, damage=[3] * 6)
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    confirm = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] > 0 and not result.json().get('pending_counterspell')
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == result.json()
    slots, sorcery, enemy_slots, hp, action, bonus, pending_counter = await state(db_session, counter_battle)
    assert slots['1st'] == 3 and slots['2nd'] == (1 if level else 2) and sorcery == 6
    assert enemy_slots['3rd'] == 2 and hp == 100 - result.json()['damage']
    assert action and not bonus and not pending_counter


@pytest.mark.parametrize('mode', ['not-learned', 'no-points', 'ordinary-silenced', 'out-of-range'])
async def test_rejected_subtle_or_ordinary_attempt_preserves_resources(client, db_session, counter_battle, mode):
    session, caster, combat, headers, _ = counter_battle
    body = await configure(db_session, counter_battle, learned=mode != 'not-learned',
        points=0 if mode == 'no-points' else 7, conditions=['silenced'] if mode == 'ordinary-silenced' else [])
    if mode == 'ordinary-silenced':
        body.pop('metamagic')
    if mode == 'out-of-range':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 40, 'y': 5}}
        await db_session.commit()
    before = await state(db_session, counter_battle)
    response = await client.post(f'/game/combat/{session.id}/spell-roll', headers=headers, json=body)
    assert response.status_code == 400, response.text
    assert await state(db_session, counter_battle) == before
    assert not get_turn_state(combat, caster.id).get('pending_spell')


async def test_subtle_proposal_rechecks_points_and_returns_the_same_no_cost_cancellation(client,
        db_session, counter_battle):
    session, caster, combat, headers, _ = counter_battle
    body = await configure(db_session, counter_battle, points=1)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await state(db_session, counter_battle))[1] == 1
    other = await client.post(url + '/spell-roll', headers=headers, json={**body, 'metamagic': 'quickened'})
    assert other.status_code == 409, other.text
    caster.class_resources = {**caster.class_resources, 'sorcery_points': 0}
    await db_session.commit()
    before = await state(db_session, counter_battle)
    confirm = {'pending_spell_id': first.json()['pending_spell_id']}
    final = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert final.status_code == 200 and final.json()['cancelled'], final.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == final.json()
    assert await state(db_session, counter_battle) == before
    assert not get_turn_state(combat, caster.id).get('pending_spell')


async def test_subtle_burning_hands_waives_both_free_hands_but_keeps_area_and_save(client,
        db_session, counter_battle, combat_server_dice):
    session, _, _, headers, _ = counter_battle
    body = await configure(db_session, counter_battle)
    body.update(spell_name='灼热之手', spell_level=1, aoe_center='6_5', area_include_origin=False)
    url = f'/game/combat/{session.id}/spell'
    before = await state(db_session, counter_battle)
    ordinary = await client.post(url, headers=headers, json={k: v for k, v in body.items() if k != 'metamagic'})
    assert ordinary.status_code == 400, ordinary.text
    assert any(word in ordinary.text for word in ('双手', '空手'))
    assert await state(db_session, counter_battle) == before
    combat_server_dice(d20=[1], damage=[3, 3, 3])
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result.get('pending_counterspell') and not result['pending_save']
    assert (await client.post(url, headers=headers, json=body)).json() == result
    slots, sorcery, enemy_slots, hp, action, bonus, pending_counter = await state(db_session, counter_battle)
    assert slots['1st'] == 2 and sorcery == 6 and enemy_slots['3rd'] == 2
    assert hp == 91 and action and not bonus and not pending_counter
