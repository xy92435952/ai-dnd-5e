"""Delegated Cure Wounds casts select a server-owned target, rank and payment."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.artificer_initiate_service import AI_ACTION_SOURCE, RESOURCE_KEY
from services.character_control_service import set_character_control
from services.combat_ai_cure_wounds_service import AI_DISTANT_CURE
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_illusions import command
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_disguise import create
from tests.integration.test_artificer_initiate_ready_cure_wounds import FEAT
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_distant_cure_wounds import learn
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
FREE = '奇械师入门免费次数'
SECOND = '奇械师入门 · 2环法术位'


async def battle(client, db, two_observers, sample_module, sample_user, *, use_slot=False, x=5, z=5, hp=8):
    made = await create(client, db, sample_module, sample_user, two_observers[3], slot_caster=use_slot, feats=[FEAT])
    assert made.status_code == 200, made.text
    caster = await db.get(Character, made.json()['id'])
    if use_slot:
        caster.spell_slots = {'1st': 2, '2nd': 1}
    setup = await attach(db, two_observers, caster, sample_user)
    session, _, patient, owner, guest = setup
    combat = await open_battle(client, db, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        patient.id: {'x': x, 'y': 5, 'z': z}}
    patient.hp_current = hp
    patient.derived = {**patient.derived, 'hp_max': 30}
    set_character_control(session, caster, user_id=None, policy='automatic')
    await db.commit()
    return session, combat, caster, patient, owner, guest


def model_select(monkeypatch, *, payment=None, action='spell', trigger_id=None):
    seen = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：', 1)[1].split('\n', 1)[0]
        options = json.loads(raw)
        seen.extend(options)
        picked = next((o for o in options if payment and o.get('payment') == payment
            and o.get('action_type') == action), None)
        if picked is None:
            picked = next((o for o in options if o.get('action_type') == 'dodge'), None)
        return SimpleNamespace(content=json.dumps({'option_id': (picked or {}).get('option_id', 'unlisted'),
            'target_id': 'invented', 'target_ids': ['invented', 'other'], 'spell_level': 9, AI_ACTION_SOURCE: 'invented',
            AI_DISTANT_CURE: False, 'metamagic': 'twinned', 'rolls': [8, 8, 8], 'trigger_id': trigger_id}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: model)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    return model, seen


@pytest.mark.parametrize('use_slot', [False, True])
async def test_delegated_cure_wounds_pays_only_selected_resource_and_replays(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, use_slot):
    session, combat, caster, patient, owner, guest = await battle(
        client, db_session, two_observers, sample_module, sample_user, use_slot=use_slot, hp=0 if use_slot else 8)
    if use_slot:
        patient.death_saves = {'successes': 1, 'failures': 1}
        patient.conditions = ['unconscious', 'prone']
        await db_session.commit()
    model, options = model_select(monkeypatch, payment=SECOND if use_slot else FREE)
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5] if use_slot else [4])
    route, request = f'/game/combat/{session.id}/ai-turn', command(combat)
    assert (await client.post(route, headers=guest, json=request)).status_code == 403
    assert not model.ainvoke.await_count
    response = await send(client, route, owner, request)
    result = response.json()
    assert model.ainvoke.await_count == 1
    assert {o['payment'] for o in options if o.get('action_name') == '治愈创伤'} == (
        {FREE, '奇械师入门 · 1环法术位', SECOND} if use_slot else {FREE})
    assert all(AI_ACTION_SOURCE not in o for o in options)
    assert AI_ACTION_SOURCE not in response.text and 'invented' not in response.text
    assert result['target_id'] == patient.id
    assert result['spell_result']['spell']['spell_level'] == (2 if use_slot else 1)
    assert result['spell_result']['heal'] == (12 if use_slot else 7)
    assert result['target_state']['hp_current'] == (12 if use_slot else 15)
    assert (await send(client, route, owner, request)).json() == result
    assert (await client.post(route, headers=guest, json=request)).status_code == 403
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.spell_slots == ({'1st': 2, '2nd': 0} if use_slot else {})
    assert caster.class_resources[RESOURCE_KEY] == int(use_slot)
    assert patient.hp_current == (12 if use_slot else 15)
    if use_slot:
        assert not patient.death_saves and 'unconscious' not in patient.conditions and 'prone' in patient.conditions
    assert rolls == ([(8, 4), (8, 5)] if use_slot else [(8, 4)])


@pytest.mark.parametrize('condition', ['too_high', 'construct', 'silenced', 'empty'])
async def test_illegal_or_unfunded_delegated_healing_has_no_option(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, condition):
    session, combat, caster, patient, owner, _ = await battle(
        client, db_session, two_observers, sample_module, sample_user, z=6 if condition == 'too_high' else 5)
    if condition == 'construct':
        patient.race = 'Construct'
    if condition == 'silenced':
        caster.conditions = ['silenced']
        caster.condition_durations = {'silenced': 5}
    if condition == 'empty':
        caster.class_resources = {**caster.class_resources, RESOURCE_KEY: 0}
    await db_session.commit()
    _, options = model_select(monkeypatch)
    _, rolls = recorded_dice
    result = await send(client, f'/game/combat/{session.id}/ai-turn', owner, command(combat))
    assert not any(o.get('action_name') == '治愈创伤' for o in options)
    assert not result.json().get('spell_result') and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert patient.hp_current == 8 and caster.class_resources[RESOURCE_KEY] == int(condition != 'empty')


@pytest.mark.parametrize('answer', ['counterspell', 'decline'])
async def test_delegated_paid_heal_keeps_intelligence_across_counterspell_window(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, answer):
    session, combat, caster, patient, owner, guest = await battle(
        client, db_session, two_observers, sample_module, sample_user)
    patient.char_class, patient.level = 'Wizard', 5
    patient.derived = {**calc_derived('Wizard', 5, patient.ability_scores), 'hp_max': 30}
    patient.known_spells = patient.prepared_spells = ['Counterspell']
    patient.spell_slots = {'3rd': 1}
    await db_session.commit()
    model, _ = model_select(monkeypatch, payment=FREE)
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4])
    route, request = f'/game/combat/{session.id}', command(combat)
    waiting = await send(client, route+'/ai-turn', owner, request)
    assert waiting.json()['pending_counterspell'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources[RESOURCE_KEY] == 0 and not caster.spell_slots
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.feats = []
    await db_session.commit()
    reaction = await prompt(client, session, patient, guest)
    body = choice(patient, combat, reaction, answer, spell_slot_level=3 if answer == 'counterspell' else None)
    settled = await send(client, route+'/reaction', guest, body)
    assert (await send(client, route+'/reaction', guest, body)).json() == settled.json()
    final = await send(client, route+'/ai-turn', owner, request)
    assert not final.json().get('pending_counterspell')
    assert AI_ACTION_SOURCE not in final.text
    assert (await send(client, route+'/ai-turn', owner, request)).json() == final.json()
    await db_session.refresh(patient)
    await db_session.refresh(caster)
    assert model.ainvoke.await_count == 1
    assert patient.hp_current == (8 if answer == 'counterspell' else 15)
    assert patient.spell_slots['3rd'] == int(answer == 'decline')
    assert caster.class_resources[RESOURCE_KEY] == 0 and not caster.spell_slots
    assert rolls == ([] if answer == 'counterspell' else [(8, 4)])



DISTANT_PAYMENT = ' · 远程法术（1点术法点）'


@pytest.mark.parametrize('mode', ['feat_free', 'feat_slot', 'learned_slot'])
async def test_delegated_distant_cure_wounds_selects_a_single_payment(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, mode):
    session, combat, caster, patient, owner, guest = await battle(
        client, db_session, two_observers, sample_module, sample_user, use_slot=True, x=10, z=30)
    learn(caster)
    if mode == 'learned_slot':
        caster.feats = []
        caster.known_spells = ['Cure Wounds']
    await db_session.commit()

    payment = {'feat_free': FREE, 'feat_slot': SECOND, 'learned_slot': '2环法术位'}[mode]
    model, options = model_select(monkeypatch, payment=payment + DISTANT_PAYMENT)
    set_rolls, rolls = recorded_dice
    rank = 1 if mode == 'feat_free' else 2
    set_rolls(damage=[4, 5][:rank])
    route, request = f'/game/combat/{session.id}/ai-turn', command(combat)
    result = (await send(client, route, owner, request)).json()
    assert result['target_id'] == patient.id
    assert result['spell_result']['spell']['spell_level'] == rank
    assert result['spell_result']['spell']['metamagic'] == 'distant'
    restored = {'feat_free': 7, 'feat_slot': 12, 'learned_slot': 13}[mode]
    assert result['spell_result']['heal'] == restored
    assert model.ainvoke.await_count == 1
    cures = [o for o in options if o.get('action_name') == '治愈创伤']
    assert {o['payment'] for o in cures} == {label + DISTANT_PAYMENT for label in (
        ('1环法术位', '2环法术位') if mode == 'learned_slot' else (FREE, '奇械师入门 · 1环法术位', SECOND))}
    assert all(o['target_id'] == patient.id and o['metamagic'] == 'distant'
        and AI_ACTION_SOURCE not in o and AI_DISTANT_CURE not in o for o in cures)
    assert (await send(client, route, owner, request)).json() == result
    assert (await client.post(route, headers=guest, json=request)).status_code == 403
    assert AI_DISTANT_CURE not in json.dumps(result) and 'invented' not in json.dumps(result)
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.class_resources['sorcery_points'] == 0
    assert caster.class_resources[RESOURCE_KEY] == int(mode != 'feat_free')
    assert caster.spell_slots == {'1st': 2, '2nd': int(rank == 1)}
    assert patient.hp_current == 8 + restored
    assert rolls == [(8, roll) for roll in [4, 5][:rank]]


@pytest.mark.parametrize('obstacle', ['elevation', 'no_points', 'unlearned', 'cover', 'touch'])
async def test_delegated_distant_cure_wounds_checks_range_cover_and_cost(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, obstacle):
    touch = obstacle == 'touch'
    session, combat, caster, patient, owner, _ = await battle(client, db_session, two_observers,
        sample_module, sample_user, use_slot=True, x=5 if touch else 10,
        z=5 if touch else 31 if obstacle == 'elevation' else 30)
    learn(caster)
    if obstacle == 'no_points':
        caster.class_resources = {**caster.class_resources, 'sorcery_points': 0}
    elif obstacle == 'unlearned':
        caster.class_resources = {**caster.class_resources, 'metamagic_known': ['subtle', 'extended']}
    elif obstacle == 'cover':
        combat.grid_data = {**(combat.grid_data or {}), '7_5': 'wall'}
    await db_session.commit()
    _, options = model_select(monkeypatch, payment=FREE if touch else None)
    set_rolls, rolls = recorded_dice
    if touch:
        set_rolls(damage=[4])
    result = (await send(client, f'/game/combat/{session.id}/ai-turn', owner, command(combat))).json()
    cures = [o for o in options if o.get('action_name') == '治愈创伤']
    assert bool(cures) is touch
    assert all('metamagic' not in o for o in cures)
    assert bool(result.get('spell_result')) is touch
    if touch:
        assert result['spell_result']['spell'].get('metamagic') is None
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert caster.class_resources['sorcery_points'] == int(obstacle != 'no_points')
    assert caster.class_resources[RESOURCE_KEY] == int(not touch)
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    assert patient.hp_current == (15 if touch else 8)
    assert rolls == ([(8, 4)] if touch else [])


@pytest.mark.parametrize('outcome', ['decline', 'counterspell', 'moved'])
async def test_delegated_distant_cure_wounds_replays_its_original_counterspell_cast(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, outcome):
    session, combat, caster, patient, owner, guest = await battle(
        client, db_session, two_observers, sample_module, sample_user, use_slot=True, x=10, z=30)
    learn(caster)
    patient.char_class, patient.level = 'Wizard', 5
    patient.known_spells = patient.prepared_spells = ['Counterspell']
    patient.spell_slots = {'3rd': 1}
    await db_session.commit()

    model, _ = model_select(monkeypatch, payment=FREE + DISTANT_PAYMENT)
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4])
    route, request = f'/game/combat/{session.id}', command(combat)
    waiting = (await send(client, route+'/ai-turn', owner, request)).json()
    assert waiting['pending_counterspell'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    caster.feats = []
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['subtle', 'extended']}
    if outcome == 'moved':
        combat.entity_positions = {**combat.entity_positions, patient.id: {'x': 10, 'y': 5, 'z': 31}}
    await db_session.commit()

    reaction = await prompt(client, session, patient, guest)
    countered = outcome == 'counterspell'
    body = choice(patient, combat, reaction, 'counterspell' if countered else 'decline',
        spell_slot_level=3 if countered else None)
    settled = (await send(client, route+'/reaction', guest, body)).json()
    assert (await send(client, route+'/reaction', guest, body)).json() == settled
    final = (await send(client, route+'/ai-turn', owner, request)).json()
    assert not final.get('pending_counterspell')
    assert (await send(client, route+'/ai-turn', owner, request)).json() == final
    assert (await client.post(route+'/ai-turn', headers=guest, json=request)).status_code == 403
    assert AI_DISTANT_CURE not in json.dumps(final)
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert model.ainvoke.await_count == 1
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    assert patient.spell_slots['3rd'] == int(not countered)
    assert patient.hp_current == (15 if outcome == 'decline' else 8)
    assert rolls == ([(8, 4)] if outcome == 'decline' else [])



@pytest.mark.parametrize('moved', [False, True])
async def test_slow_delayed_distant_cure_wounds_keeps_its_paid_range(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, moved):
    session, combat, caster, patient, owner, guest = await battle(
        client, db_session, two_observers, sample_module, sample_user, use_slot=True, x=10, z=30)
    learn(caster)
    caster.conditions = ['slowed']
    combat.turn_order = combat.turn_order[:2]
    await db_session.commit()

    model, _ = model_select(monkeypatch, payment=FREE + DISTANT_PAYMENT)
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[11, 20], damage=[4])
    route, root = f'/game/combat/{session.id}', command(combat)
    declared = (await send(client, route+'/ai-turn', owner, root)).json()
    assert declared['spell_result']['dice']['slow_spell_delayed']
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert rolls == [(20, 11)]

    if moved:
        combat.entity_positions = {**combat.entity_positions, patient.id: {'x': 10, 'y': 5, 'z': 31}}
        await db_session.commit()
    await send(client, route+'/end-turn', guest, {**command(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    follow_up = command(combat)
    result = (await send(client, route+'/ai-turn', owner, follow_up)).json()
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    await db_session.refresh(combat)
    assert patient.hp_current == (8 if moved else 15)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    assert not get_turn_state(combat, caster.id).get('_slow_delayed_spell')
    if moved:
        assert not result.get('spell_result')
        assert not any(faces == 8 for faces, _ in rolls)
    else:
        assert result['spell_result']['spell']['metamagic'] == 'distant'
        assert model.ainvoke.await_count == 1
        assert [value for faces, value in rolls if faces == 8] == [4]
        assert (await send(client, route+'/ai-turn', owner, follow_up)).json() == result
    assert (await send(client, route+'/ai-turn', owner, root)).json() == declared

async def twinned_battle(client, db, observers, module, user, *, hp=8):
    setup = await battle(client, db, observers, module, user, use_slot=True, hp=hp)
    _, _, caster, patient, _, _ = setup
    learn(caster)
    caster.class_resources = {**caster.class_resources,
        'sorcery_points': 2, 'metamagic_known': ['twinned', 'distant']}
    caster.hp_current = 29
    caster.derived = {**caster.derived, 'hp_max': 30}
    if hp == 0:
        patient.conditions = ['unconscious', 'prone']
        patient.death_saves = {'successes': 1, 'failures': 1}
    await db.commit()
    return setup


def twinned_payment(label, rank):
    return f'{label} · 孪生法术（{rank}点术法点）'


@pytest.mark.parametrize('source', ['feat_free', 'feat_slot', 'learned_slot'])
async def test_delegated_twinned_healing_uses_only_the_engine_pair_and_one_payment(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, source):
    session, combat, caster, patient, owner, guest = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user, hp=0)
    if source == 'learned_slot':
        caster.feats = []
        caster.known_spells = ['Cure Wounds']
    elif source == 'feat_free':
        caster.conditions = ['hidden']
    await db_session.commit()
    rank = 1 if source == 'feat_free' else 2
    label = {'feat_free': FREE, 'feat_slot': SECOND, 'learned_slot': '2环法术位'}[source]
    model, options = model_select(monkeypatch, payment=twinned_payment(label, rank))
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5][:rank])
    route, request = f'/game/combat/{session.id}/ai-turn', command(combat)
    assert (await client.post(route, headers=guest, json=request)).status_code == 403
    result = (await send(client, route, owner, request)).json()
    healed = {'feat_free': 7, 'feat_slot': 12, 'learned_slot': 13}[source]
    assert result['spell_result']['spell']['metamagic'] == 'twinned'
    assert result['spell_result']['spell']['spell_level'] == rank
    assert [(row['target_id'], row['heal']) for row in result['spell_result']['target_results']] == [(patient.id, healed), (caster.id, 1)]
    options = [row for row in options if row.get('metamagic') == 'twinned' and row.get('action_type') == 'spell']
    assert options and all(row['target_ids'] == [patient.id, caster.id] for row in options)
    assert all(AI_ACTION_SOURCE not in row and '_twinned_cure_wounds' not in row for row in options)
    assert '_twinned_cure_wounds' not in json.dumps(result) and 'invented' not in json.dumps(result)
    assert (await send(client, route, owner, request)).json() == result
    assert model.ainvoke.await_count == 1
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['action_used']
    assert (patient.hp_current, caster.hp_current) == (healed, 30)
    assert patient.conditions == ['prone'] and not patient.death_saves
    assert caster.class_resources['sorcery_points'] == 2 - rank
    assert caster.class_resources[RESOURCE_KEY] == int(source != 'feat_free')
    assert caster.spell_slots == {'1st': 2, '2nd': int(rank == 1)}
    assert rolls == [(8, value) for value in [4, 5][:rank]]


@pytest.mark.parametrize('boundary', ['elevation', 'hidden', 'healthy', 'no_points', 'unlearned', 'only_one_point'])
async def test_delegated_twinned_menu_filters_each_target_and_the_paid_rank(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, boundary):
    session, combat, caster, patient, owner, _ = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user)
    if boundary == 'elevation':
        combat.entity_positions = {**combat.entity_positions, patient.id: {'x': 5, 'y': 5, 'z': 6}}
    elif boundary == 'hidden':
        patient.conditions = ['hidden']
    elif boundary == 'healthy':
        patient.hp_current = 30
    elif boundary == 'unlearned':
        caster.class_resources = {**caster.class_resources, 'metamagic_known': ['distant', 'extended']}
    else:
        caster.class_resources = {**caster.class_resources, 'sorcery_points': int(boundary == 'only_one_point')}
    await db_session.commit()
    _, options = model_select(monkeypatch)
    await send(client, f'/game/combat/{session.id}/ai-turn', owner, command(combat))
    assert {row['spell_level'] for row in options if row.get('metamagic') == 'twinned'
        and row.get('action_type') == 'spell'} == (
        {1} if boundary == 'only_one_point' else set())


@pytest.mark.parametrize('outcome', ['decline', 'counterspell', 'moved'])
async def test_delegated_twinned_counterspell_preserves_the_paid_pair_and_casting_ability(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, outcome):
    session, combat, caster, patient, owner, guest = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user)
    patient.char_class, patient.level = 'Wizard', 5
    patient.known_spells = patient.prepared_spells = ['Counterspell']
    patient.spell_slots = {'3rd': 1}
    await db_session.commit()
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2))
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5])
    route, request = f'/game/combat/{session.id}', command(combat)
    waiting = (await send(client, route+'/ai-turn', owner, request)).json()
    assert waiting['pending_counterspell'] and not rolls
    for row in (caster, combat):
        await db_session.refresh(row)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    caster.feats = []
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.derived = calc_derived('Sorcerer', caster.level, caster.ability_scores)
    if outcome == 'moved':
        hero = combat.entity_positions[caster.id]
        combat.entity_positions = {**combat.entity_positions, caster.id: {**hero, 'x': 3}}
    await db_session.commit()
    reaction = await prompt(client, session, patient, guest)
    body = choice(patient, combat, reaction, 'counterspell' if outcome == 'counterspell' else 'decline',
        spell_slot_level=3 if outcome == 'counterspell' else None)
    settled = (await send(client, route+'/reaction', guest, body)).json()
    assert (await send(client, route+'/reaction', guest, body)).json() == settled
    final = (await send(client, route+'/ai-turn', owner, request)).json()
    assert not final.get('pending_counterspell')
    assert (await send(client, route+'/ai-turn', owner, request)).json() == final
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert model.ainvoke.await_count == 1
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    assert patient.hp_current == (20 if outcome == 'decline' else 8)
    assert patient.spell_slots['3rd'] == int(outcome != 'counterspell')
    assert rolls == ([(8, 4), (8, 5)] if outcome == 'decline' else [])


@pytest.mark.parametrize('moved', [True, False])
async def test_slow_delayed_delegated_twinned_healing_revalidates_both_targets(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, moved):
    session, combat, caster, patient, owner, guest = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user)
    caster.conditions = ['slowed']
    combat.turn_order = combat.turn_order[:2]
    await db_session.commit()
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2))
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[11, 20], damage=[4, 5])
    route, original = f'/game/combat/{session.id}', command(combat)
    declared = (await send(client, route+'/ai-turn', owner, original)).json()
    assert declared['spell_result']['dice']['slow_spell_delayed']
    for row in (combat, caster):
        await db_session.refresh(row)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    if moved:
        combat.entity_positions = {**combat.entity_positions, patient.id: {'x': 5, 'y': 5, 'z': 6}}
        await db_session.commit()
    await send(client, route+'/end-turn', guest, {**command(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    follow_up = command(combat)
    finished = (await send(client, route+'/ai-turn', owner, follow_up)).json()
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert (patient.hp_current, caster.hp_current) == ((8, 29) if moved else (20, 30))
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    assert not get_turn_state(combat, caster.id).get('_slow_delayed_spell')
    assert (await send(client, route+'/ai-turn', owner, original)).json() == declared
    if not moved:
        assert finished['spell_result']['spell']['metamagic'] == 'twinned'
        assert (await send(client, route+'/ai-turn', owner, follow_up)).json() == finished
        assert model.ainvoke.await_count == 1
    assert [value for faces, value in rolls if faces == 8] == ([] if moved else [4, 5])



async def test_delegated_delayed_twinned_healing_can_be_handed_back_without_retargeting(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice):
    session, combat, caster, patient, owner, guest = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user)
    caster.conditions = ['slowed']
    combat.turn_order = combat.turn_order[:2]
    await db_session.commit()
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2))
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[11], damage=[4, 5])
    route, original = f'/game/combat/{session.id}', command(combat)
    declared = (await send(client, route+'/ai-turn', owner, original)).json()
    assert declared['spell_result']['dice']['slow_spell_delayed']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    set_character_control(session, caster, user_id=sample_user.id)
    await db_session.commit()
    await send(client, route+'/end-turn', guest, {**command(combat), 'request_id': str(uuid4())})
    view = (await client.get(route, headers=owner)).json()
    completion, = view['turn_states'][caster.id]['slow_spell_completions']
    assert completion['available'] and completion['target_selection_locked']
    assert completion['target_ids'] == [patient.id, caster.id]
    original_completion = {'pending_spell_id': completion['pending_spell_id']}
    assert (await client.post(route+'/spell-confirm', headers=guest, json=original_completion)).status_code == 403
    changed = {**original_completion, 'completion_target_ids': [caster.id, patient.id]}
    assert (await client.post(route+'/spell-confirm', headers=owner, json=changed)).status_code == 400
    assert rolls == [(20, 11)]
    resolved = (await send(client, route+'/spell-confirm', owner, original_completion)).json()
    assert (await send(client, route+'/spell-confirm', owner, original_completion)).json() == resolved
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert (patient.hp_current, caster.hp_current) == (20, 30)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    assert model.ainvoke.await_count == 1 and rolls == [(20, 11), (8, 4), (8, 5)]


async def test_delegated_twinned_rolls_back_both_heals_and_payment_on_second_failure(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice):
    from fastapi import HTTPException
    from services import combat_spell_application_service as application

    session, combat, caster, patient, owner, _ = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user)
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2))
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5])
    route, request = f'/game/combat/{session.id}/ai-turn', command(combat)
    original = application.apply_spell_heal_to_target

    async def fail_after_first(db, target_id, heal, **options):
        if target_id == caster.id:
            raise HTTPException(503, 'Injected second recipient failure')
        return await original(db, target_id, heal, **options)

    with monkeypatch.context() as patch:
        patch.setattr(application, 'apply_spell_heal_to_target', fail_after_first)
        failed = await client.post(route, headers=owner, json=request)
    assert failed.status_code == 503, failed.text
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert (patient.hp_current, caster.hp_current) == (8, 29)
    assert caster.class_resources['sorcery_points'] == 2 and caster.spell_slots['2nd'] == 1
    assert not get_turn_state(combat, caster.id).get('action_used')

    set_rolls(damage=[4, 5])
    settled = (await send(client, route, owner, request)).json()
    assert (await send(client, route, owner, request)).json() == settled
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert (patient.hp_current, caster.hp_current) == (20, 30)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    assert model.ainvoke.await_count == 2 and rolls == [(8, 4), (8, 5)] * 2



async def test_delegated_twinned_heals_the_active_form_and_projects_both_recipients(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice):
    from services.ws_manager import ws_manager

    session, combat, caster, patient, owner, _ = await twinned_battle(
        client, db_session, two_observers, sample_module, sample_user, hp=30)
    patient.char_class, patient.level = 'Druid', 5
    patient.class_resources = {'wild_shape_active': 'Black Bear', 'wild_shape_hp': 3}
    await db_session.commit()
    model_select(monkeypatch, payment=twinned_payment(FREE, 1))
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4])
    route, request = f'/game/combat/{session.id}/ai-turn', command(combat)
    socket = AsyncMock()
    await ws_manager.connect(session.id, patient.user_id, socket)
    try:
        result = (await send(client, route, owner, request)).json()
        expected = [(patient.id, 7), (caster.id, 1)]
        assert [(row['target_id'], row['heal']) for row in result['target_results']] == expected
        frames = [call.args[0] for call in socket.send_json.await_args_list if call.args[0].get('target_results')]
        frame, = frames
        assert [(row['target_id'], row['heal']) for row in frame['target_results']] == expected
        assert '_twinned_cure_wounds' not in json.dumps(frame)
        assert (await send(client, route, owner, request)).json() == result
        assert len([call for call in socket.send_json.await_args_list if call.args[0].get('target_results')]) == 1
    finally:
        await ws_manager.disconnect(socket)
    await db_session.refresh(patient)
    assert patient.hp_current == 30 and patient.class_resources['wild_shape_hp'] == 10
    assert rolls == [(8, 4)]
