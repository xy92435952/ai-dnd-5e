"""A paid world Absorb is inactive until its original Counterspell stack closes."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.exploration_counter_context import budget
from tests.unit.test_world_return_absorb_164 import scene  # noqa: F401


async def pay(scene):
    from services.world_banishment_return_absorb import offer_world_return_absorb, resolve_world_return_absorb
    session, actor, event = scene
    event.update(position={'x': 1, 'y': 1}, actor_id=actor.id)
    prompt = await offer_world_return_absorb(None, session, event, actor)
    req = SimpleNamespace(prompt_id=prompt['id'], character_id=actor.id,
        reaction_type='absorb_elements', spell_slot_level=3, indomitable_die=None)
    effect = await resolve_world_return_absorb(None, session, event, actor, prompt, req)
    assert effect['outcome'] == 'pending'
    assert actor.hp_current == 100 and actor.spell_slots == {'1st': 2, '3rd': 0}
    assert actor.id in budget(session).used
    assert 'fire_resistance' not in actor.conditions and 'absorb_elements' not in actor.class_resources
    return session, actor, event


@pytest.mark.parametrize('outcome', ['resolved', 'countered'])
async def test_paid_absorb_only_activates_when_original_counter_stack_resolves(scene, outcome):
    from services.world_banishment_return_absorb import settle_world_return_absorb
    session, actor, event = await pay(scene)
    effect = settle_world_return_absorb(session, event, actor, outcome=outcome)
    assert effect['slot_level'] == 3 and effect['slot_used'] == '3rd' and effect['reaction_spent']
    assert effect['counterspelled'] is (outcome == 'countered')
    assert ('fire_resistance' in actor.conditions) is (outcome == 'resolved')
    assert ('absorb_elements' in actor.class_resources) is (outcome == 'resolved')
    before = deepcopy((event, actor.spell_slots, actor.class_resources, actor.conditions, session.game_state))
    assert settle_world_return_absorb(session, event, actor, outcome=outcome) == effect
    assert (event, actor.spell_slots, actor.class_resources, actor.conditions, session.game_state) == before
    with pytest.raises(HTTPException) as exc:
        settle_world_return_absorb(session, event, actor, outcome='countered' if outcome == 'resolved' else 'resolved')
    assert exc.value.status_code == 409


@pytest.mark.parametrize('changed', ['hazard', 'save', 'position', 'payment'])
async def test_paid_absorb_rejects_replaced_original_parent_without_activation(scene, changed):
    from services.world_banishment_return_absorb import settle_world_return_absorb
    session, actor, event = await pay(scene)
    if changed == 'hazard': event['hazard']['rolled_damage'] = 99
    if changed == 'save': event['save']['success'] = True
    if changed == 'position': event['position']['x'] = 2
    if changed == 'payment': event['absorb_payment']['slot_level'] = 9
    before = deepcopy((event, actor.spell_slots, actor.class_resources, actor.conditions, session.game_state))
    with pytest.raises(HTTPException) as exc:
        settle_world_return_absorb(session, event, actor, outcome='resolved')
    assert exc.value.status_code == 409
    assert (event, actor.spell_slots, actor.class_resources, actor.conditions, session.game_state) == before


async def test_new_offer_rejects_replaced_return_position_before_any_payment(scene):
    from services.world_banishment_return_absorb import offer_world_return_absorb, resolve_world_return_absorb
    session, actor, event = scene
    event.update(position={'x': 1, 'y': 1}, actor_id=actor.id)
    prompt = await offer_world_return_absorb(None, session, event, actor)
    event['position']['x'] = 2
    req = SimpleNamespace(prompt_id=prompt['id'], character_id=actor.id,
        reaction_type='absorb_elements', spell_slot_level=3, indomitable_die=None)
    before = deepcopy((actor.spell_slots, actor.class_resources, actor.conditions, session.game_state))
    with pytest.raises(HTTPException) as exc:
        await resolve_world_return_absorb(None, session, event, actor, prompt, req)
    assert exc.value.status_code == 409
    assert (actor.spell_slots, actor.class_resources, actor.conditions, session.game_state) == before
