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
    ('image', 'delegated'),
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
    command = {'entity_id': visitor.id, 'action_text': '闪避', 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    dice = dice_spy(monkeypatch)
    dodged = await send(client, route + '/action', guest, command)
    assert dodged.json()['turn_state']['action_used'] and dodged.json()['turn_state']['dodging']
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
    answer = choice(caster, combat, ready_prompt, response_kind)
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
    if response_kind == 'ready_spell':
        instance, = (effects.narrative_cantrips if variant == 'image' else effects.disguises).values()
        assert instance.spell_save_dc == 15
        assert state['reaction_used'] and caster.concentration is None
        assert state['ready_action_resolved']['trigger'] == 'target_dodges'
    else:
        assert not effects.narrative_cantrips and not effects.disguises
        assert not state['reaction_used'] and state['ready_action'] and caster.concentration
