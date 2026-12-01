"""Dodge resolves before a ready appearance spell can react."""
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import enable, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('variant, response_kind', [
    ('image', 'ready_spell'), ('disguise', 'ready_spell'), ('image', 'decline'), ('image', 'unseen'),
    ('image', 'delegated'), ('image', 'extra_action'),
])
async def test_dodge_completes_before_appearance_ready_is_offered(
        client, db_session, two_observers, monkeypatch, variant, response_kind):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    route = f'/game/combat/{session.id}'
    declare = {**declaration(caster, combat, visitor.id, variant), 'trigger': 'target_dodges'}
    invalid = await client.post(route + '/ready-action', headers=owner,
        json={**declare, 'trigger_match': 'enters_reach'})
    assert invalid.status_code == 400
    declared = await send(client, route + '/ready-action', owner, declare)
    assert declared.json()['concentration_started']
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    await send(client, route + '/move', guest, movement(combat, visitor, 3))
    await db_session.refresh(combat)
    assert PROMPT not in get_turn_state(combat, caster.id)
    if response_kind == 'unseen':
        await db_session.refresh(caster)
        caster.conditions = [*(caster.conditions or []), 'blinded']
        await db_session.commit()
    if response_kind == 'delegated':
        from services.character_control_service import set_character_control

        await db_session.refresh(session)
        set_character_control(session, caster, user_id=None, policy='automatic')
        await db_session.commit()
    if response_kind == 'extra_action':
        from services.combat_turn_state_service import save_turn_state

        save_turn_state(combat, visitor.id, {**get_turn_state(combat, visitor.id), 'additional_actions_remaining': 1})
        await db_session.commit()
    command = {'entity_id': visitor.id, 'action_text': '闪避', 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    dice = dice_spy(monkeypatch)
    dodged = await send(client, route + '/action', guest, command)
    assert dodged.json()['turn_state']['action_used'] == (response_kind != 'extra_action')
    assert dodged.json()['turn_state']['dodging']
    assert '_dodge_ready_event' not in dodged.text
    assert (await send(client, route + '/action', guest, command)).content == dodged.content
    await db_session.refresh(session)
    await db_session.refresh(combat)
    before = read_gameplay_state(session).adjudication
    if response_kind == 'delegated':
        image, = before.narrative_cantrips.values()
        assert image.spell_save_dc == 15
        assert get_turn_state(combat, caster.id)['reaction_used']
        assert PROMPT not in get_turn_state(combat, caster.id)
        assert '_dodge_ready_event' not in get_turn_state(combat, visitor.id)
        dice.assert_not_called()
        return
    assert not before.narrative_cantrips and not before.disguises
    assert not get_turn_state(combat, caster.id)['reaction_used']
    if response_kind == 'unseen':
        assert PROMPT not in get_turn_state(combat, caster.id)
        assert get_turn_state(combat, caster.id)['ready_action']
        dice.assert_not_called()
        return

    ready_prompt = await waiting_choice(client, route, owner, caster)
    assert '完成闪避' in ready_prompt['context']
    assert 'movement_owner_id' not in ready_prompt
    guest_view = await client.get(route, headers=guest)
    assert ready_prompt['pending_reaction_id'] not in guest_view.text
    assert '_dodge_ready_event' not in guest_view.text
    answer = choice(caster, combat, ready_prompt, 'ready_spell' if response_kind == 'extra_action' else response_kind)
    assert (await client.post(route + '/reaction', headers=guest, json=answer)).status_code == 403
    responded = await send(client, route + '/reaction', owner, answer)
    assert responded.json()['reaction_resolved']
    assert (await send(client, route + '/reaction', owner, answer)).content == responded.content
    assert (await send(client, route + '/action', guest, command)).content == dodged.content
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    state = get_turn_state(combat, caster.id)
    dice.assert_not_called()
    assert PROMPT not in state
    assert '_dodge_ready_event' not in get_turn_state(combat, visitor.id)
    assert caster.spell_slots['1st'] == (1 if variant == 'disguise' else 2)
    assert combat.entity_positions[visitor.id]['x'] == 3
    effects = read_gameplay_state(session).adjudication
    if response_kind in {'ready_spell', 'extra_action'}:
        instance, = (effects.narrative_cantrips if variant == 'image' else effects.disguises).values()
        assert instance.spell_save_dc == 15
        assert state['reaction_used'] and caster.concentration is None
        assert state['ready_action_resolved']['trigger'] == 'target_dodges'
    else:
        assert not effects.narrative_cantrips and not effects.disguises
        assert not state['reaction_used'] and state['ready_action'] and caster.concentration


@pytest.mark.parametrize('dodger_kind, response_kind, variant', [
    ('companion', 'ready_spell', 'image'), ('enemy', 'decline', 'disguise'),
    ('enemy', 'ready_spell', 'disguise'),
])
async def test_ai_dodge_pauses_then_resumes_without_replanning(
        client, db_session, two_observers, monkeypatch, dodger_kind, response_kind, variant):
    from unittest.mock import AsyncMock

    from services.character_control_service import set_character_control
    from tests.integration.test_ai_illusions import command

    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    enemy = session.game_state['enemies'][0]
    dodger_id = visitor.id if dodger_kind == 'companion' else enemy['id']
    if dodger_kind == 'enemy':
        combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
        combat.entity_positions = {**combat.entity_positions, dodger_id: {'x': 8, 'y': 5, 'z': 0}}
    else:
        set_character_control(session, visitor, user_id=None, policy='automatic')
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    await send(client, route + '/ready-action', owner,
        {**declaration(caster, combat, dodger_id, variant), 'trigger': 'target_dodges'})
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    position = combat.entity_positions[dodger_id]
    plan = AsyncMock(return_value={'action_type': 'dodge', '_planned': True, 'reason': '守住阵地。'})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    request = command(combat)
    dice = dice_spy(monkeypatch)
    waiting = await send(client, route + '/ai-turn', owner, request)
    assert waiting.json()['action'] == 'dodge' and waiting.json()['next_turn_index'] == 1
    incoming = await waiting_choice(client, route, owner, caster)
    assert waiting.json()['reaction_prompt']['pending_reaction_id'] == incoming['pending_reaction_id']
    assert (await send(client, route + '/ai-turn', owner, request)).content == waiting.content
    assert plan.await_count == 1
    guest_view = await client.get(route, headers=guest)
    assert incoming['pending_reaction_id'] not in guest_view.text
    assert '_dodge_ready_event' not in guest_view.text
    assert (await client.post(route + '/ai-turn', headers=guest, json=request)).status_code == 403
    await db_session.refresh(combat)
    assert turn_token(combat) == request['expected_turn_token']
    assert get_turn_state(combat, dodger_id)['dodging'] and get_turn_state(combat, dodger_id)['action_used']

    answer = choice(caster, combat, incoming, response_kind)
    assert (await client.post(route + '/reaction', headers=guest, json=answer)).status_code == 403
    reaction = await send(client, route + '/reaction', owner, answer)
    assert reaction.json()['ai_turn_resumable']
    assert (await send(client, route + '/reaction', owner, answer)).content == reaction.content
    await db_session.refresh(combat)
    assert turn_token(combat) == request['expected_turn_token']
    result = await send(client, route + '/ai-turn', owner, request)
    assert result.json()['next_turn_index'] == 2 and result.json()['reaction_prompt'] is None
    assert (await send(client, route + '/ai-turn', owner, request)).content == result.content
    assert plan.await_count == 1
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert combat.entity_positions[dodger_id] == position
    assert get_turn_state(combat, dodger_id)['dodging']
    assert '_dodge_ready_event' not in get_turn_state(combat, dodger_id)
    state = get_turn_state(combat, caster.id)
    effects = read_gameplay_state(session).adjudication
    if response_kind == 'ready_spell':
        instance, = (effects.narrative_cantrips if variant == 'image' else effects.disguises).values()
        assert instance.spell_save_dc == 15 and state['reaction_used']
    else:
        assert state['ready_action'] and caster.concentration and not state['reaction_used']
        assert not effects.narrative_cantrips and not effects.disguises
    assert caster.spell_slots['1st'] == (1 if variant == 'disguise' else 2)
    dice.assert_not_called()


@pytest.mark.parametrize('caster_kind, automatic_dodger', [
    ('companion', False), ('enemy', False), ('companion', True),
])
async def test_ai_can_select_dodge_for_appearance_ready(
        client, db_session, two_observers, monkeypatch, caster_kind, automatic_dodger):
    from tests.integration.test_ai_illusions import command, enemy_turn, pick, setup

    session, hero, visitor, owner, guest = two_observers
    if caster_kind == 'companion':
        combat = await setup(client, db_session, two_observers)
        caster_id, dodger, headers = hero.id, visitor, guest
    else:
        combat, caster_id = await enemy_turn(client, db_session, two_observers, 'Minor Illusion')
        dodger, headers = visitor, guest
    route = f'/game/combat/{session.id}'
    model, seen = pick(monkeypatch, '木椅图像', action='ready_spell', trigger='target_dodges')
    staged = await send(client, route + '/ai-turn', owner, command(combat))
    assert staged.json()['action'] == 'ready_action'
    menu = next(option['ready_triggers'] for option in seen[0]
        if option.get('presentation') == '木椅图像' and option['action_type'] == 'ready_spell')
    assert [row['id'] for row in menu].count('target_dodges') == 1
    await db_session.refresh(combat)
    hold = get_turn_state(combat, caster_id)['ready_action']
    assert hold['target_id'] == dodger.id and hold['trigger'] == 'target_dodges'
    assert 'trigger_square' not in hold and 'trigger_match' not in hold
    assert hold['ready_declaration_origin']['payload']['trigger'] == 'target_dodges'
    if automatic_dodger:
        from unittest.mock import AsyncMock
        from services.character_control_service import set_character_control

        await db_session.refresh(session)
        set_character_control(session, dodger, user_id=None, policy='automatic')
        await db_session.commit()
        plan = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
        command_body = command(combat)
        dodged = await send(client, route + '/ai-turn', owner, command_body)
        assert dodged.json()['next_turn_index'] == 2 and dodged.json()['reaction_prompt'] is None
        assert (await send(client, route + '/ai-turn', owner, command_body)).content == dodged.content
        assert plan.await_count == 1
    else:
        command_body = {'entity_id': dodger.id, 'action_text': '闪避', 'request_id': str(uuid4()), **command(combat)}
        dodged = await send(client, route + '/action', headers, command_body)
        assert dodged.json()['turn_state']['dodging']
        assert (await send(client, route + '/action', headers, command_body)).content == dodged.content
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert get_turn_state(combat, caster_id)['reaction_used']
    assert get_turn_state(combat, caster_id)['ready_action_resolved']['trigger'] == 'target_dodges'
    appearance, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert appearance.caster_id == caster_id and appearance.spell_save_dc == (17 if caster_kind == 'enemy' else 15)
    assert model.ainvoke.await_count == 1


@pytest.mark.parametrize('entry, variant, automatic, verify_rollback', [
    ('patient_defense', 'image', False, False),
    ('patient_defense', 'disguise', True, True),
    ('text', 'disguise', False, True),
    ('text', 'image', True, False),
])
async def test_feature_and_text_dodge_share_paid_ready_trigger(
        client, db_session, two_observers, monkeypatch, entry, variant, automatic, verify_rollback):
    from unittest.mock import AsyncMock

    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived

    session, caster, dodger, owner, guest = two_observers
    await enable(db_session, caster)
    feature = entry == 'patient_defense'
    if feature:
        dodger.char_class, dodger.level = 'Monk', 2
        dodger.derived = calc_derived('Monk', 2, dodger.ability_scores)
        dodger.class_resources = {'ki_remaining': 0}
        await db_session.commit()
        monkeypatch.setattr('api.combat.class_features.narrate_action', AsyncMock(return_value=None))
    else:
        monkeypatch.setattr('services.input_guard.classify_player_input',
            AsyncMock(return_value={'verdict': 'allowed'}))
        parser = AsyncMock(return_value={'actions': [
            {'type': 'move', 'target_pos': {'x': 3, 'y': 5}},
            {'type': 'dodge', 'damage_dice': '100d100'},
            *([] if automatic else [{'type': 'move', 'target_pos': {'x': 2, 'y': 5}}]),
        ]})
        monkeypatch.setattr('services.action_parser.parse_combat_action', parser)
    combat = await open_battle(client, db_session, two_observers)
    route = f'/game/combat/{session.id}'
    await send(client, route+'/ready-action', owner,
        {**declaration(caster, combat, dodger.id, variant), 'trigger': 'target_dodges'})
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    expected_turn = turn_token(combat)
    binding = {'combat_id': combat.id, 'expected_turn_token': expected_turn}
    if feature:
        path = route+'/class-feature'
        command = {**binding, 'request_id': str(uuid4()), 'entity_id': dodger.id,
            'feature_name': 'ki_patient_defense'}
        rejected = await client.post(path, headers=guest, json=command)
        assert rejected.status_code == 400 and 'ki points' in rejected.text
        await db_session.refresh(combat)
        assert not get_turn_state(combat, dodger.id)['bonus_action_used']
        assert PROMPT not in get_turn_state(combat, caster.id)
        await db_session.refresh(dodger)
        dodger.class_resources = {'ki_remaining': 2}
        await db_session.commit()
    else:
        path = '/game/action'
        command = {**binding, 'idempotency_key': str(uuid4()), 'character_id': dodger.id,
            'session_id': session.id, 'action_text': '后退一格，闪避。'}
    if automatic:
        await db_session.refresh(session)
        set_character_control(session, caster, user_id=None, policy='automatic')
        await db_session.commit()

    dice = dice_spy(monkeypatch)
    if verify_rollback:
        from services import combat_dodge_ready_service

        original = combat_dodge_ready_service.after_dodge

        async def fail_after_resolution(*args, **kwargs):
            await original(*args, **kwargs)
            raise RuntimeError('Dodge trigger commit fault')

        with monkeypatch.context() as probe:
            probe.setattr(combat_dodge_ready_service, 'after_dodge', fail_after_resolution)
            with pytest.raises(RuntimeError, match='Dodge trigger commit fault'):
                await client.post(path, headers=guest, json=command)
        await db_session.refresh(combat)
        await db_session.refresh(session)
        assert not get_turn_state(combat, dodger.id)['dodging']
        assert combat.entity_positions[dodger.id]['x'] == 4
        assert PROMPT not in get_turn_state(combat, caster.id)
        assert not read_gameplay_state(session).adjudication.disguises
        if feature:
            await db_session.refresh(dodger)
            assert dodger.class_resources['ki_remaining'] == 2
    response = await send(client, path, guest, command)
    assert (await send(client, path, guest, command)).content == response.content
    assert '_dodge_ready_event' not in response.text and 'target_dodges' not in response.text
    assert (await client.post(path, headers=owner, json=command)).status_code == (403 if feature else 409)
    if feature:
        assert response.json()['class_resources']['ki_remaining'] == 1
        assert 'ready_action_results' not in response.json()['special_action']
    else:
        assert response.json()['awaiting_resolution'] is not automatic
        assert response.json()['combat_update']['reaction_pending'] is not automatic
        assert parser.await_count == 1 + int(verify_rollback)

    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = get_turn_state(combat, dodger.id)
    assert state['dodging']
    assert state['bonus_action_used'] is feature
    assert state['action_used'] is not feature
    assert combat.entity_positions[dodger.id]['x'] == (4 if feature else 3)
    if automatic:
        assert response.json()['ready_action_results'][0]['applied']
        assert PROMPT not in get_turn_state(combat, caster.id)
    else:
        pending = await waiting_choice(client, route, owner, caster)
        assert pending['pending_reaction_id'] not in response.text
        assert pending['pending_reaction_id'] not in (await client.get(route, headers=guest)).text
        denied_turn = await client.post(route+'/end-turn', headers=guest,
            json={**binding, 'request_id':str(uuid4())})
        assert denied_turn.status_code == 409
        request = choice(caster, combat, pending, 'ready_spell')
        released = await send(client, route+'/reaction', owner, request)
        assert released.json()['ready_action_results'][0]['applied']
        assert (await send(client, route+'/reaction', owner, request)).content == released.content
        assert (await send(client, path, guest, command)).content == response.content
        await db_session.refresh(session)
        await db_session.refresh(combat)

    assert turn_token(combat) == expected_turn
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert not get_turn_state(combat, dodger.id).get('_dodge_ready_event')
    adjudication = read_gameplay_state(session).adjudication
    instance, = (adjudication.narrative_cantrips if variant == 'image' else adjudication.disguises).values()
    assert instance.spell_save_dc == 15
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == (1 if variant == 'disguise' else 2)
    if feature:
        await db_session.refresh(dodger)
        assert dodger.class_resources['ki_remaining'] == 1
    dice.assert_not_called()
