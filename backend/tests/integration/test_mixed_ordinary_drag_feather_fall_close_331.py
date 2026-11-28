"""A paid carrier-only Feather Fall must close with its original movement."""

from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock, world_tick
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import slots
from tests.integration.test_enemy_dragged_backup_feather_fall_326 import enemy
from tests.integration.test_enemy_dragged_feather_fall_262 import request, snapshot
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND
from tests.integration.test_mixed_ordinary_drag_feather_fall_331 import open_carrier_fall, prepare_mixed_fall
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def test_closing_paid_carrier_feather_fall_completes_the_original_move(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, npc, helper, endpoint, original, operator, _ = await prepare_mixed_fall(
        db_session, authored_reaction_drop, monkeypatch, nested=True)
    session, combat, carrier, payer = battle.session, battle.combat, battle.carrier, battle.observer
    _, prompt = await open_carrier_fall(client, battle, endpoint, original, operator)
    party_cast = fall_choice(payer, combat, prompt, [carrier])
    waiting = await request(client, battle, '/reaction', battle.host, party_cast)
    await snapshot(db_session, battle)
    window, = windows(session).values()
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    assert window.reactor_id == helper.id
    assert window.cast_state['fall_snapshot']['version'] == 2
    assert window.cast_state['payment']['target_ids'] == [carrier.id]
    assert window.stack[-1].caster_id == battle.target_id
    assert payer.spell_slots == {'1st': 1}
    assert enemy(battle, battle.target_id)['spell_slots'] == {'3rd': 0}
    assert enemy(battle, npc)['spell_slots'] == slots(0, 0)
    passengers = {battle.target_id, SECOND}
    assert all(is_falling_under_protection(session, combat, target) for target in passengers)
    assert not is_falling_under_protection(session, combat, carrier.id)
    assert all(get_turn_state(combat, identity)['reaction_used'] for identity in (npc, payer.id, battle.target_id))
    before = deepcopy(combat.entity_positions)
    tick = world_tick(session)
    assert battle.rolls == battle.original_rolls

    await finish_combat_clock(db_session, session, combat)
    assert movement_frame(combat, carrier.id, 0) is None
    assert get_turn_state(combat, carrier.id)['movement_used'] == 2
    assert not get_turn_state(combat, helper.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)

    assert not session.combat_active and not windows(session) and world_tick(session) == tick + 1
    assert all(enemy(battle, target)['hp_current'] == 100 for target in passengers)
    assert payer.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 1}
    assert carrier.hp_current == 30
    saved = deepcopy(session.game_state)
    moved = await request(client, battle, endpoint, operator, original)
    cancelled = await request(client, battle, '/reaction', battle.host, party_cast)
    effect = cancelled['reaction_effect']
    assert effect['outcome'] == 'cancelled' and effect['target_ids'] == [carrier.id]
    assert effect['feather_fall_descents'] == []
    assert await request(client, battle, endpoint, operator, original) == moved
    assert await request(client, battle, '/reaction', battle.host, party_cast) == cancelled
    await db_session.refresh(session)
    assert battle.rolls == battle.original_rolls and session.game_state == saved

    assert moved['entity_positions'] == before
    assert moved['movement_cost'] == moved['movement_used'] == 2
    assert [(cell['x'], cell['y']) for cell in moved['movement_path']] == [(4, 6)]
    stale = []
    for label, response in (('move', moved), ('reaction', cancelled),
                            ('reaction.movement_result', cancelled.get('movement_result') or {})):
        if not response.get('combat_over'):
            stale.append(f'{label}.combat_over')
        for flag in ('pending_movement', 'pending_counterspell', 'pending_defense',
                     'pending_damage', 'pending_save', 'pending_concentration', 'reaction_prompt'):
            if response.get(flag):
                stale.append(f'{label}.{flag}')
        for field in ('movement', 'dice_result', 'special_action'):
            if (response.get(field) or {}).get('pending'):
                stale.append(f'{label}.{field}.pending')
    assert not stale, ', '.join(stale)
    assert moved['movement_stop'] == {'reason': 'combat_ended', 'to': before[carrier.id]}
    assert cancelled['movement_result']['movement_stop'] == moved['movement_stop']
