"""Explicit Absorb slots through real commands, saved parents and next-turn hits."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.integration.test_spell_defense_counterspell import spell_defense_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_absorb_elements_lifecycle import absorb_battle, end_turn  # noqa: F401
from tests.integration.test_active_damage_reactions import (
    damage_battle, hit_battle, active_battle, protection_battle, incoming_battle, roll_damage,
)  # noqa: F401

pytestmark = pytest.mark.integration


def forbid_new_dice(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError('A saved receipt must not roll any new die')
    monkeypatch.setattr('services.dnd_dice.random.randint', fail)


async def open_spell_hit(client, db, battle, dice):
    session, _, combat, headers, body, ward = battle[:6]
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 2, '2nd': 0, '3rd': 1}
    set_character_control(session, ward, user_id=session.user_id)
    body['spell_name'] = '火焰射线'
    await db.commit()
    dice(d20=[10], damage=[3])
    url, root, waiting = await start(client, battle[:6])
    assert waiting['pending_save'], waiting
    public = (await client.get(url, headers=headers)).json()
    return url, root, public['turn_states'][ward.id]['pending_attack_reaction']


async def state(db, session, combat, ward):
    for obj in (session, combat, ward):
        await db.refresh(obj)
    return deepcopy((session.game_state, combat.turn_states, ward.spell_slots,
                     ward.hp_current, ward.conditions, ward.class_resources))


async def test_spell_prompt_selects_high_slot_and_freezes_original_receipt(
    client, db_session, shield_battle, combat_server_dice, monkeypatch,
):
    session, _, combat, headers, _, ward = shield_battle
    url, root, pending = await open_spell_hit(client, db_session, shield_battle, combat_server_dice)
    options = [o for o in pending['options'] if o['type'] == 'absorb_elements']
    assert [o['spell_slot_level'] for o in options] == [1, 3], options
    answer = {**choice(ward, combat, pending, 'absorb_elements'), 'spell_slot_level': 3}
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    assert reply.json()['damage'] == 3 and not reply.json().get('pending_save'), reply.text
    before = await state(db_session, session, combat, ward)
    assert ward.spell_slots == {'1st': 2, '2nd': 0, '3rd': 0}
    assert ward.hp_current == 97
    assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert ward.class_resources['absorb_elements']['slot_level'] == 3
    forbid_new_dice(monkeypatch)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reply.json()
    changed = await client.post(url + '/reaction', headers=headers, json={**answer, 'spell_slot_level': 1})
    assert changed.status_code == 409, changed.text
    completed = await client.post(url + '/spell-confirm', headers=headers, json=root)
    assert completed.status_code == 200 and completed.json()['damage'] == 3, completed.text
    assert await state(db_session, session, combat, ward) == before


@pytest.mark.parametrize('level,status_code', [(2, 409), (True, 422), (10, 422)])
async def test_bad_selected_slot_never_falls_back_or_spends(
    client, db_session, shield_battle, combat_server_dice, level, status_code,
):
    session, _, combat, headers, _, ward = shield_battle
    url, _, pending = await open_spell_hit(client, db_session, shield_battle, combat_server_dice)
    before = await state(db_session, session, combat, ward)
    answer = {**choice(ward, combat, pending, 'absorb_elements'), 'spell_slot_level': level}
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code == status_code, rejected.text
    assert await state(db_session, session, combat, ward) == before
    refreshed = (await client.get(url, headers=headers)).json()
    assert refreshed['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == pending['pending_reaction_id']


async def test_omitted_slot_keeps_legacy_lowest_choice_and_receipt(
    client, db_session, shield_battle, combat_server_dice,
):
    session, _, combat, headers, _, ward = shield_battle
    url, _, pending = await open_spell_hit(client, db_session, shield_battle, combat_server_dice)
    answer = choice(ward, combat, pending, 'absorb_elements')
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    before = await state(db_session, session, combat, ward)
    assert ward.spell_slots == {'1st': 1, '2nd': 0, '3rd': 1}
    assert ward.class_resources['absorb_elements']['damage_dice'] == '1d6'
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reply.json()
    assert await state(db_session, session, combat, ward) == before


@pytest.mark.parametrize('feat_slot', [False, True])
async def test_high_slot_actual_retaliation_cast_then_next_turn_melee_rider_once(
    client, db_session, absorb_battle, combat_server_dice, monkeypatch, feat_slot,
):
    from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE

    session, _, combat, headers, ward, actor, body = absorb_battle
    if feat_slot:
        actor.feats = [{'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Absorb Elements', 'tool': 'smith'}]
        actor.class_resources = {**actor.class_resources, RESOURCE_KEY: 1}
        actor.known_spells = actor.prepared_spells = []
    actor.level = 13
    actor.derived = {**calc_derived('Fighter', 13, actor.ability_scores, 'Eldritch Knight'), 'hp_max': 30}
    actor.spell_slots = {'1st': 2, '3rd': 1}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1])
    waiting, root = await roll_damage(client, absorb_battle)
    assert waiting['pending_retaliation'], waiting
    url = f'/game/combat/{session.id}'
    pending = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_attack_reaction']
    answer = {**choice(actor, combat, pending, 'absorb_elements'), 'spell_slot_level': 3}
    if feat_slot:
        answer['absorb_elements_source'] = SLOT_SOURCE
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    await db_session.refresh(actor)
    assert actor.spell_slots == {'1st': 2, '3rd': 0}
    assert actor.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert actor.class_resources['absorb_elements']['eligible_turn_token'] is None
    if feat_slot:
        assert actor.class_resources[RESOURCE_KEY] == 1
    assert not (await client.post(url + '/damage-roll', headers=headers, json=root)).json()['pending_save']
    await end_turn(client, db_session, absorb_battle)
    await end_turn(client, db_session, absorb_battle)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert 'cold_resistance' not in actor.conditions
    assert actor.class_resources['absorb_elements']['eligible_turn_token'] == turn_token(combat)
    body.update(request_id=str(uuid4()), expected_turn_token=turn_token(combat))
    combat_server_dice(d20=[15], damage=[6])
    hit, attack = await roll_damage(client, absorb_battle)
    cold = [p for p in hit['damage_components'] if p['damage_type'] == 'cold']
    assert len(cold) == 1 and cold[0]['damage'] == 18, hit
    await db_session.refresh(actor)
    assert 'absorb_elements' not in actor.class_resources
    if hit.get('pending_retaliation'):
        decline = await client.post(url + '/reaction', headers=headers,
            json=choice(actor, combat, hit['reaction_prompt'], 'decline'))
        assert decline.status_code == 200, decline.text
    before = await state(db_session, session, combat, actor)
    forbid_new_dice(monkeypatch)
    repeated = await client.post(url + '/damage-roll', headers=headers, json=attack)
    assert repeated.status_code == 200 and repeated.json()['damage_components'] == hit['damage_components']
    assert await state(db_session, session, combat, actor) == before


async def test_high_slot_paid_defense_counter_parent_keeps_level_and_exact_replay(
    client, db_session, spell_defense_battle, combat_server_dice, monkeypatch,
):
    session, caster, combat, headers, _, ward, peer = spell_defense_battle
    url, root, pending = await open_spell_hit(client, db_session, spell_defense_battle, combat_server_dice)
    for obj in (session, caster, combat, ward, peer):
        await db_session.refresh(obj)
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, char_class='Wizard', level=7, equipment={}, class_resources={})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    answer = {**choice(ward, combat, pending, 'absorb_elements'), 'spell_slot_level': 3}
    paid = await client.post(url + '/reaction', headers=headers, json=answer)
    assert paid.status_code == 200 and paid.json()['pending_counterspell'], paid.text
    for obj in (session, combat, ward):
        await db_session.refresh(obj)
    window = next(iter(read_gameplay_state(session).adjudication.instant_counter_windows.values()))
    assert window.cast_state['payment']['slot_level'] == 3
    assert ward.spell_slots == {'1st': 2, '2nd': 0, '3rd': 0} and ward.hp_current == 100
    assert 'absorb_elements' not in ward.class_resources
    ward.known_spells = ward.prepared_spells = []
    await db_session.commit()
    request = counter_choice(peer, combat, await counter_prompt(client, session, peer, headers), spell_slot_level=4)
    final = await client.post(url + '/reaction', headers=headers, json=request)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert final.json()['damage'] == 3
    await db_session.refresh(ward)
    assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert ward.hp_current == 97 and ward.spell_slots == {'1st': 2, '2nd': 0, '3rd': 0}
    before = await state(db_session, session, combat, ward)
    forbid_new_dice(monkeypatch)
    for payload in (answer, request):
        first = await client.post(url + '/reaction', headers=headers, json=payload)
        second = await client.post(url + '/reaction', headers=headers, json=payload)
        assert first.status_code == second.status_code == 200 and first.json() == second.json()
        assert first.json()['damage'] == 3 and not first.json().get('pending_save')
    assert (await client.post(url + '/spell-confirm', headers=headers, json=root)).json()['damage'] == 3
    assert await state(db_session, session, combat, ward) == before
