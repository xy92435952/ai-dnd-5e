"""Public AI turn, movement and reaction paths for a Twinned Ready declaration."""
from unittest.mock import AsyncMock

import pytest

from services.artificer_initiate_service import AI_ACTION_SOURCE, RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.character_control_service import set_character_control
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state
from services.metamagic_service import TWINNED_CURE_WOUNDS
from tests.integration.test_ai_illusions import command
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_ai_cure_wounds import FREE, SECOND, model_select, twinned_payment
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_ready_illusions import choice, movement, waiting_choice
from tests.integration.test_twinned_ready_cure_wounds import battlefield
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def delegated_battle(client, db, observers, module, user, *, free=False, counter=False):
    result = await battlefield(client, db, observers, module, user, counter=counter, points=1 if free else 2)
    session, combat, caster, mover, ally, _, _ = result
    set_character_control(session, caster, user_id=None, policy='automatic')
    ally.hp_current, ally.conditions, ally.death_saves = (30 if free else 8), [], None
    mover.hp_current = 8
    mover.derived = {**mover.derived, 'hp_max': 30}
    if free:
        combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 2, 'y': 5, 'z': 0}}
    await db.commit()
    return result


@pytest.mark.parametrize('variant', ['slot', 'free', 'hidden', 'handoff', 'learned'])
async def test_ai_twinned_ready_pays_once_and_uses_the_two_current_contacts(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, variant):
    free = variant == 'free'
    session, combat, caster, mover, ally, owner, guest = await delegated_battle(
        client, db_session, two_observers, sample_module, sample_user, free=free)
    if variant == 'learned':
        caster.feats = []
        caster.known_spells = ['Cure Wounds']
        await db_session.commit()
    rank = 1 if free else 2
    payment = FREE if free else '2环法术位' if variant == 'learned' else SECOND
    model, options = model_select(monkeypatch, payment=twinned_payment(payment, rank),
        action='ready_spell', trigger_id='enters_reach' if free else 'fabricated')
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5][:rank])
    route, original = f'/game/combat/{session.id}', command(combat)
    assert (await client.post(route+'/ai-turn', headers=guest, json=original)).status_code == 403
    declared = (await send(client, route+'/ai-turn', owner, original)).json()
    assert declared['action'] == 'ready_action' and declared['concentration_started']
    assert not rolls and model.ainvoke.await_count == 1
    assert (await send(client, route+'/ai-turn', owner, original)).json() == declared
    ready_options = [o for o in options if o.get('metamagic') == 'twinned' and o['action_type'] == 'ready_spell']
    assert ready_options and all(o['target_id'] == mover.id and 'target_ids' not in o for o in ready_options)
    assert {r['id'] for r in ready_options[0]['ready_triggers']} == (
        {'enters_reach'} if free else {'any_movement', 'enters_reach'})
    assert TWINNED_CURE_WOUNDS not in str(declared) and 'ready_twinned_cast' not in str(declared)
    for row in (session, combat, caster):
        await db_session.refresh(row)
    paid = get_turn_state(combat, caster.id)['ready_action']
    assert paid['trigger_match'] == ('enters_reach' if free else 'any_movement')
    assert paid['target_id'] == mover.id
    assert paid['ready_declaration_origin']['payload'].get('spell_resource') == (
        SOURCE_ID if free else None if variant == 'learned' else SLOT_SOURCE)
    assert caster.spell_slots == {'1st': 2, '2nd': int(free)}
    assert caster.class_resources[RESOURCE_KEY] == int(not free)
    assert caster.class_resources['sorcery_points'] == 0
    assert get_turn_state(combat, caster.id).get('reaction_used') is not True

    if variant == 'handoff':
        set_character_control(session, caster, user_id=sample_user.id)
        await db_session.commit()
    if variant == 'hidden':
        mover.conditions = ['hidden']
        await db_session.commit()
        unseen = (await send(client, route+'/move', guest, movement(combat, mover, 9))).json()
        assert not unseen.get('ready_action_results') and not rolls
        await db_session.refresh(mover)
        await db_session.refresh(combat)
        assert get_turn_state(combat, caster.id)['ready_action'] == paid
        assert not get_turn_state(combat, caster.id).get('reaction_used')
        mover.conditions = []
        await db_session.commit()

    moving = movement(combat, mover, 5 if free else 10 if variant == 'hidden' else 9)
    reply = (await send(client, route+'/move', guest, moving)).json()
    if variant == 'handoff':
        assert reply['pending_movement'] and not rolls
        private = await waiting_choice(client, route, owner, caster)
        assert {row['id'] for row in private['release_targets']['candidates']} == {caster.id, ally.id}
        guest_view = (await client.get(route, headers=guest)).json()
        assert not guest_view['turn_states'].get(caster.id, {}).get(PROMPT)
        release = {**choice(caster, combat, private, 'ready_spell'),
            'ready_spell_target_ids': [ally.id, caster.id]}
        assert (await client.post(route+'/reaction', headers=guest, json=release)).status_code == 403
        reaction = await send(client, route+'/reaction', owner, release)
        assert (await send(client, route+'/reaction', owner, release)).json() == reaction.json()
        reply = (await send(client, route+'/move', guest, moving)).json()
    settled, = reply['ready_action_results']
    primary = mover if free else ally
    heal = 7 if free else 13 if variant == 'learned' else 12
    assert [(row['target_id'], row['heal']) for row in settled['target_results']] == [(primary.id, heal), (caster.id, 1)]
    assert (await send(client, route+'/move', guest, moving)).json() == reply
    for row in (combat, caster, mover, ally):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert not caster.concentration and not get_turn_state(combat, caster.id).get('ready_action')
    expected_hp = (30, 15, 30) if free else (30, 8, 8 + heal)
    assert (caster.hp_current, mover.hp_current, ally.hp_current) == expected_hp
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['2nd'] == int(free)
    assert rolls == [(8, value) for value in [4, 5][:rank]] and model.ainvoke.await_count == 1


@pytest.mark.parametrize('answer', ['counterspell', 'decline'])
async def test_ai_twinned_ready_counterspell_reuses_paid_declaration_and_advances_once(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, answer):
    session, combat, caster, mover, ally, owner, guest = await delegated_battle(
        client, db_session, two_observers, sample_module, sample_user, counter=True)
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2), action='ready_spell')
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5])
    route, original = f'/game/combat/{session.id}', command(combat)
    declared = (await send(client, route+'/ai-turn', owner, original)).json()
    assert declared['pending_counterspell'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    pending = await counter_prompt(client, session, mover, guest)
    response = counter_choice(mover, combat, pending, answer, spell_slot_level=3 if answer == 'counterspell' else None)
    settled = (await send(client, route+'/reaction', guest, response)).json()
    assert (await send(client, route+'/reaction', guest, response)).json() == settled
    restored = (await send(client, route+'/ai-turn', owner, original)).json()
    assert not restored.get('pending_counterspell')
    assert (await send(client, route+'/ai-turn', owner, original)).json() == restored
    for row in (caster, mover, combat):
        await db_session.refresh(row)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == mover.id
    holds = answer == 'decline'
    assert bool(get_turn_state(combat, caster.id).get('ready_action')) is holds
    assert bool(caster.concentration) is holds
    assert mover.spell_slots['3rd'] == int(holds)
    moving = movement(combat, mover, 9)
    reply = (await send(client, route+'/move', guest, moving)).json()
    assert bool(reply.get('ready_action_results')) is holds
    await db_session.refresh(ally)
    assert ally.hp_current == (20 if holds else 8)
    assert rolls == ([(8, 4), (8, 5)] if holds else []) and model.ainvoke.await_count == 1


async def test_forged_delegated_twinned_ready_does_not_pay_or_create_a_hold(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice):
    session, combat, caster, mover, ally, owner, _ = await delegated_battle(
        client, db_session, two_observers, sample_module, sample_user)
    fake = {'_planned': True, 'action_type': 'ready_spell', 'action_name': '治愈创伤', 'spell_level': 2,
        TWINNED_CURE_WOUNDS: True, AI_ACTION_SOURCE: SLOT_SOURCE, 'target_id': mover.id,
        '_ready_spell_trigger': {'id': 'any_movement', 'target_id': ally.id}}
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value=fake))
    reply = await send(client, f'/game/combat/{session.id}/ai-turn', owner, command(combat))
    assert not reply.json().get('ready_action') and not reply.json().get('pending_counterspell')
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert not caster.concentration and not get_turn_state(combat, caster.id).get('ready_action')
    assert caster.spell_slots['2nd'] == caster.class_resources[RESOURCE_KEY] == 1
    assert caster.class_resources['sorcery_points'] == 2 and not recorded_dice[1]



@pytest.mark.parametrize('interrupt', ['out_of_reach', 'second_heal_failure'])
async def test_ai_twinned_ready_keeps_the_paid_hold_until_a_release_succeeds(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, recorded_dice, interrupt):
    from fastapi import HTTPException
    from services import combat_spell_application_service as application

    session, combat, caster, mover, ally, owner, guest = await delegated_battle(
        client, db_session, two_observers, sample_module, sample_user)
    model, _ = model_select(monkeypatch, payment=twinned_payment(SECOND, 2), action='ready_spell')
    set_rolls, rolls = recorded_dice
    set_rolls(damage=[4, 5])
    route = f'/game/combat/{session.id}'
    await send(client, route+'/ai-turn', owner, command(combat))
    await db_session.refresh(combat)
    original_positions = combat.entity_positions
    moving = movement(combat, mover, 9)
    if interrupt == 'out_of_reach':
        combat.entity_positions = {**original_positions, ally.id: {'x': 5, 'y': 5, 'z': 6}}
        await db_session.commit()
        unaffected = (await send(client, route+'/move', guest, moving)).json()
        assert not unaffected.get('ready_action_results') and not rolls
    else:
        original = application.apply_spell_heal_to_target

        async def abort_second(db, identity, heal, **options):
            if identity == caster.id:
                raise HTTPException(503, 'Injected second recipient failure')
            return await original(db, identity, heal, **options)

        with monkeypatch.context() as fault:
            fault.setattr(application, 'apply_spell_heal_to_target', abort_second)
            failed = await client.post(route+'/move', headers=guest, json=moving)
        assert failed.status_code == 503, failed.text
        assert rolls == [(8, 4), (8, 5)]
        set_rolls(damage=[4, 5])

    for row in (combat, caster, ally):
        await db_session.refresh(row)
    assert (caster.hp_current, ally.hp_current) == (29, 8)
    assert caster.concentration and get_turn_state(combat, caster.id).get('ready_action')
    assert not get_turn_state(combat, caster.id).get('reaction_used')
    assert caster.spell_slots['2nd'] == caster.class_resources['sorcery_points'] == 0
    if interrupt == 'out_of_reach':
        assert combat.entity_positions[mover.id]['x'] == 9
        combat.entity_positions = {**combat.entity_positions, ally.id: original_positions[ally.id]}
        await db_session.commit()
        moving = movement(combat, mover, 10)
    else:
        assert combat.entity_positions[mover.id]['x'] == original_positions[mover.id]['x']
    restored = (await send(client, route+'/move', guest, moving)).json()
    assert [row['heal'] for row in restored['ready_action_results'][0]['target_results']] == [12, 1]
    assert (await send(client, route+'/move', guest, moving)).json() == restored
    assert model.ainvoke.await_count == 1
    assert rolls == [(8, 4), (8, 5)] * (2 if interrupt == 'second_heal_failure' else 1)
