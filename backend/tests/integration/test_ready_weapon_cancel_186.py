from copy import deepcopy

import pytest

from services.combat_movement_precision_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_ready_hit_maneuvers import stage
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import (
    live_counter, ordered_counters, recorded_dice, request, resource_choice,  # noqa: F401
)

@pytest.mark.integration
@pytest.mark.parametrize('case', ['absent-source', 'absent-target', 'force-close', 'replaced-attack'])
async def test_ready_paid_shield_cancel(client, db_session, incoming_battle, recorded_dice, case):
    session, hero, combat, headers, _ = incoming_battle
    set_dice, rolls = recorded_dice
    _, hero, source, combat, headers, url, move, release, prompt = await stage(
        client, db_session, incoming_battle, set_dice, 'trip', shield=True, roll=14,
    )
    peer = await ordered_counters(db_session, session, combat, hero)
    shield = resource_choice(hero, combat, prompt, 'slot', ready=True)
    first = await request(client, 'paid', url + '/reaction', headers, shield)
    assert first['pending_counterspell'] and first['pending_movement']
    frozen = list(rolls)
    for entity in (session, combat, hero, source, peer):
        await db_session.refresh(entity)
    assert hero.spell_slots == {'1st': 0}
    if case == 'force-close':
        await leave_combat_clock(db_session, session, combat)
        session.combat_active = False
        await db_session.commit()
        finished = await request(client, 'closed-shield', url + '/reaction', headers, shield)
        assert finished['combat_over'] and not finished['pending_movement']
    else:
        decision = await live_counter(client, 'await-counter', url, headers, peer, combat, reply='decline')
        if case == 'replaced-attack':
            replacement = get_turn_state(combat, source.id)
            saved = deepcopy(replacement[FRAME])
            saved['defense_id'] = 'different-ready-window'
            replacement[FRAME] = saved
            save_turn_state(combat, source.id, replacement)
            await db_session.commit()
        else:
            actor = hero if case == 'absent-target' else source
            await mark_absent(db_session, session, combat, actor)
            # A real plane departure removes the actor's occupied cell too.
            combat.entity_positions = {key: pos for key, pos in combat.entity_positions.items() if key != actor.id}
            await db_session.commit()
        finished = await request(client, 'resolved-decline', url + '/reaction', headers, decision)
        assert not finished['pending_movement']
    assert finished['reaction_effect']['cancelled'] and not finished['pending_counterspell']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    await db_session.refresh(source)
    await db_session.refresh(peer)
    await db_session.refresh(session)
    assert hero.hp_current == 50 and hero.spell_slots == {'1st': 0}
    assert 'shield_spell' not in hero.conditions
    assert source.class_resources['superiority_dice_remaining'] == 3
    assert peer.spell_slots == {'4th': 1}
    assert rolls == frozen
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if case == 'replaced-attack':
        assert get_turn_state(combat, source.id)[FRAME] == saved
        return
    if case == 'force-close':
        from services.combat_movement_frame_service import movement_frame
        assert FRAME not in get_turn_state(combat, source.id)
        assert movement_frame(combat, hero.id) is None
    if case != 'force-close':
        (attack,) = finished['movement_result']['ready_action_results']
        assert attack['attack_result']['d20'] == 14 and attack['cancelled']
        assert FRAME not in get_turn_state(combat, source.id)
    for endpoint, payload in (('/move', move), ('/reaction', release), ('/reaction', shield)):
        body = await request(client, 'cancelled-parent', url + endpoint, headers, payload)
        assert not body['pending_movement'] and not body.get('pending_counterspell')
        assert body.get('combat_over', False) is (case == 'force-close')
        assert await request(client, 'same-cancellation', url + endpoint, headers, payload) == body
    assert rolls == frozen
