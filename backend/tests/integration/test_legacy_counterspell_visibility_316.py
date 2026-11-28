"""A persisted pre-stack Counterspell prompt must use current casting eligibility."""
from copy import deepcopy

import pytest

from services.combat_reaction_service import build_pending_spell_reaction
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_ai_counterspell import ai_shield_battle, counter_battle, root  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case', ['old-no-height', 'sixty-feet', 'sixty-five-feet', 'missing', 'occupied-hands', 'reaction-spent'])
async def test_legacy_counterspell_checks_snapshot_before_both_payments(
    client, db_session, counter_battle, combat_server_dice, case,
):
    session, combat, headers, actor, original_decision = counter_battle
    enemy_id = session.game_state['enemies'][0]['id']
    actor.spell_slots = {'3rd': 2, '4th': 1}
    actor.equipment = {}
    positions = deepcopy(combat.entity_positions)
    positions[actor.id].pop('z', None)
    if case == 'missing':
        positions.pop(enemy_id)
    elif case in {'sixty-feet', 'sixty-five-feet'}:
        positions[enemy_id]['z'] = 60 if case == 'sixty-feet' else 65
    else:
        positions[enemy_id].pop('z', None)
    if case == 'occupied-hands':
        actor.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    combat.entity_positions = positions
    old = build_pending_spell_reaction(
        caster_id=enemy_id, caster_name='Enemy mage', reactor_id=actor.id,
        spell_name='魔法飞弹', spell_level=1, spell_target_id=actor.id,
        decision=original_decision.return_value, decided_reason='saved before the durable stack',
    )
    reaction_spent = case == 'reaction-spent'
    state = {**get_turn_state(combat, actor.id), 'pending_spell_reaction': old, 'reaction_used': reaction_spent}
    save_turn_state(combat, actor.id, state)
    await db_session.commit()
    starting_npc_slots = deepcopy(session.game_state['enemies'][0]['spell_slots'])

    saved = await prompt(client, session, actor, headers)
    assert 'instant_spell_id' not in saved and saved['pending_reaction_id'] == old['pending_reaction_id']
    route = f'/game/combat/{session.id}/reaction'
    pay = choice(actor, combat, saved, 'counterspell', spell_slot_level=4)
    result = await client.post(route, headers=headers, json=pay)
    for row in (actor, session, combat):
        await db_session.refresh(row)

    if case in {'old-no-height', 'sixty-feet'}:
        assert result.status_code == 200, result.text
        assert result.json()['reaction_effect']['spell_cancelled']
        assert [option['spell_slot_level'] for option in saved['options']] == [3, 4]
        assert actor.spell_slots == {'3rd': 2, '4th': 0}
        assert session.game_state['enemies'][0]['spell_slots'] == {**starting_npc_slots, '1st': 1}
        assert get_turn_state(combat, actor.id)['reaction_used']
        assert (await client.post(route, headers=headers, json=pay)).json() == result.json()
        return

    assert result.status_code in {400, 409}, result.text
    assert saved['can_react'] and saved['options'] == []
    assert actor.spell_slots == {'3rd': 2, '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == starting_npc_slots
    assert get_turn_state(combat, actor.id)['reaction_used'] is reaction_spent
    decline = choice(actor, combat, saved, 'decline')
    if reaction_spent:
        ai_route = f'/game/combat/{session.id}/ai-turn'
        locked = await client.post(ai_route, headers=headers, json=root(combat))
        assert locked.status_code == 409 and original_decision.await_count == 0
        wrong = await client.post(route, headers=headers, json={**decline, 'pending_reaction_id': 'other-window'})
        assert wrong.status_code == 409
    settled = await client.post(route, headers=headers, json=decline)
    assert settled.status_code == 200, settled.text
    assert (await client.post(route, headers=headers, json=decline)).json() == settled.json()
    for row in (actor, session, combat):
        await db_session.refresh(row)
    assert actor.spell_slots == {'3rd': 2, '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == starting_npc_slots
    after = get_turn_state(combat, actor.id)
    assert after.get('reaction_used') is reaction_spent and not after.get('pending_spell_reaction')
    if reaction_spent:
        combat_server_dice(damage=[3])
        resumed = await client.post(ai_route, headers=headers, json=root(combat))
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()['damage'] == 12 and original_decision.await_count == 0
        await db_session.refresh(actor)
        await db_session.refresh(session)
        assert actor.hp_current == 88 and actor.spell_slots == {'3rd': 2, '4th': 1}
        assert session.game_state['enemies'][0]['spell_slots'] == {**starting_npc_slots, '1st': 1}
