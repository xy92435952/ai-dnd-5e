"""Delegated Cure Wounds casts select a server-owned target, rank and payment."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models import Character
from services.artificer_initiate_service import AI_ACTION_SOURCE, RESOURCE_KEY
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_illusions import command
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_disguise import create
from tests.integration.test_artificer_initiate_ready_cure_wounds import FEAT
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
FREE = '奇械师入门免费次数'
SECOND = '奇械师入门 · 2环法术位'


async def battle(client, db, two_observers, sample_module, sample_user, *, use_slot=False, z=5, hp=8):
    made = await create(client, db, sample_module, sample_user, two_observers[3], slot_caster=use_slot, feats=[FEAT])
    assert made.status_code == 200, made.text
    caster = await db.get(Character, made.json()['id'])
    if use_slot:
        caster.spell_slots = {'1st': 2, '2nd': 1}
    setup = await attach(db, two_observers, caster, sample_user)
    session, _, patient, owner, guest = setup
    combat = await open_battle(client, db, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        patient.id: {'x': 5, 'y': 5, 'z': z}}
    patient.hp_current = hp
    patient.derived = {**patient.derived, 'hp_max': 30}
    set_character_control(session, caster, user_id=None, policy='automatic')
    await db.commit()
    return session, combat, caster, patient, owner, guest


def model_select(monkeypatch, *, payment=None):
    seen = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：', 1)[1].split('\n', 1)[0]
        options = json.loads(raw)
        seen.extend(options)
        picked = next((o for o in options if o.get('payment') == payment), None) if payment else next(
            (o for o in options if o.get('action_type') == 'dodge'), None)
        return SimpleNamespace(content=json.dumps({'option_id': (picked or {}).get('option_id', 'unlisted'),
            'target_id': 'invented', 'spell_level': 9, AI_ACTION_SOURCE: 'invented', 'rolls': [8, 8, 8]}))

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
