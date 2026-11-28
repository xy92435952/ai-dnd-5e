"""A paid Recharge Feather Fall cannot leave an old AI turn waiting after combat."""

from copy import deepcopy

import pytest

from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_recharge_feather_fall_178 import (
    enemy, native_recharge, post, replay, state, upload_env,  # noqa: F401
)
from tests.integration.test_recharge_simultaneous_feather_fall_244 import _cast, _offered, _open, _prepare_peer


@pytest.mark.integration
@pytest.mark.parametrize('native_recharge', ['counter-counter'], indirect=True)
async def test_grouped_recharge_replays_the_original_ai_turn_after_battle_close(client, db_session, native_recharge):
    battle = native_recharge
    _, peer_drop = await _prepare_peer(db_session, battle)
    original, prompt, _ = await _open(client, db_session, battle)
    assert _offered(prompt) == {battle.ward.id, battle.peer.id}
    cast = _cast(battle, prompt, [battle.peer.id])
    waiting = await post(client, battle, 'group-paid-before-close', '/reaction', battle.guest, cast)
    assert waiting['pending_counterspell']
    assert waiting['reaction_effect']['target_ids'] == [battle.peer.id]
    await state(db_session, battle)
    window, = windows(battle.session).values()
    assert window.reactor_id == battle.backup.id
    paid_rolls = list(battle.rolls)
    positions = deepcopy(battle.combat.entity_positions)

    await finish_combat_clock(db_session, battle.session, battle.combat)
    await db_session.delete(battle.combat)
    await db_session.commit()
    for actor in (battle.session, battle.ward, battle.peer, battle.rescuer, battle.backup):
        await db_session.refresh(actor)
    assert not battle.session.combat_active and not windows(battle.session)

    reaction = await replay(client, battle, 'closed-feather-choice', '/reaction', battle.guest, cast)
    assert reaction['cancelled'] and not reaction.get('reaction_prompt')
    assert reaction['reaction_effect']['target_ids'] == [battle.peer.id]
    assert reaction['reaction_effect']['outcome'] == 'cancelled'
    assert reaction['reaction_effect']['feather_fall_descents'] == []
    saved = deepcopy(battle.session.game_state)
    terminal = await replay(client, battle, 'closed-original-ai-turn', '/ai-turn', battle.host, original)
    assert terminal.get('combat_over') is True, {
        field: terminal.get(field) for field in ('combat_over', 'pending_counterspell', 'pending_defense',
                                                'pending_damage', 'reaction_prompt')
    }
    assert all(not terminal.get(field) for field in ('pending_counterspell', 'pending_defense', 'pending_damage',
                                                    'pending_save', 'reaction_prompt', 'combat'))
    assert terminal['entity_positions'] == positions and positions[battle.peer.id] == peer_drop
    assert not terminal['special_action']['available']
    assert 'ai_counter_complete' not in terminal
    await db_session.refresh(battle.session)
    assert battle.session.game_state == saved and battle.rolls == paid_rolls
    assert battle.ward.hp_current == battle.peer.hp_current == 88
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.backup.spell_slots == {'3rd': 1}
    assert not enemy(battle, battle.source_id)['recharge_abilities'][0]['available']
