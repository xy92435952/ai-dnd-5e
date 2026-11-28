"""Exercise the retained boss-return receipt bridge with a real hazard prompt."""
from copy import deepcopy

import pytest

from api.combat.schemas import ReactionRequest
from services import combat_banishment_return_boss_service as boss_return
from services.combat_banishment_return_command_service import command_frame
from services.combat_banishment_return_hazard_service import _current_turn, begin_return_hazards
from services.combat_banishment_service import LEDGER_KEY, begin_banishment
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_legendary_turn_boundary_service import BOUNDARY
from services.combat_turn_start_effect_service import turn_start_effects
from tests.integration.test_authored_boss_npc_shield_332 import WIZARD, WAITING, open_attack, prepare
from tests.integration.test_boss_feather_fall_179 import enemy, get, native_boss, post, state, upload_env  # noqa: F401
from tests.integration.test_indomitable_hazards import choice as save_choice
from tests.integration.test_long_casting_counterspell import choice as counter_choice


@pytest.mark.integration
@pytest.mark.parametrize('native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])
async def test_countered_shield_follows_a_retained_boss_return_hazard(
        client, db_session, native_boss, monkeypatch):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    session, combat, traveler = battle.session, battle.combat, battle.peer
    enemies = deepcopy(session.game_state['enemies'])
    next(actor for actor in enemies if actor['id'] == WIZARD)['concentration'] = 'Banishment'
    session.game_state = {**session.game_state, 'enemies': enemies}
    traveler.level = 9
    traveler.class_resources = {**(traveler.class_resources or {}), 'indomitable_remaining': 1}
    position = combat.entity_positions[traveler.id]
    tile = f"{position['x']}_{position['y']}"
    combat.grid_data = {**combat.grid_data, tile: {'type': 'hazard', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    cast_id = 'b333-npc-banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=WIZARD,
        target_ids=[traveler.id], spell_level=4, cast_id=cast_id)
    await db_session.commit()

    battle.queues[20].extend([1, 1])
    battle.queues[6].append(3)
    endpoint, original, opened, at = await open_attack(client, db_session, battle)
    assert opened['pending_counterspell'] and not combat.grid_data.get(boss_return.FRAME)
    turn_before = _current_turn(combat)
    end_turn_intent = None
    if battle.kind == 'legendary':
        boundary = turn_start_effects(combat)[BOUNDARY]
        assert boundary['window_id'] == original['window_id']
        payload = boundary['origin']['payload']
        end_turn_intent = {key: value for key, value in payload.items() if key != 'kind'}
        replayed_end = await post(client, battle, 'original-end-turn-still-held', '/end-turn',
            battle.host, end_turn_intent)
        assert replayed_end['next_turn_index'] == turn_before['index']
    next_index = (turn_before['index'] + 1) % len(combat.turn_order)
    expected_turn = ({'round': turn_before['round'] + int(next_index == 0),
        'index': next_index, 'actor_id': str(combat.turn_order[next_index]['character_id'])}
        if battle.kind == 'legendary' else turn_before)

    begin = boss_return.begin_boss_return
    staged = []

    async def begin_with_retained_hazard(db, *, session, combat, **options):
        # The current NPC path normally enters a standalone return command before
        # the hazard is offered. Reorder only that dispatch in this fixture to
        # exercise the retained-prompt branch with the real arrival, save and prompt.
        assert not command_frame(combat)
        event = combat.grid_data[LEDGER_KEY]['casts'][cast_id]['targets'][traveler.id]['return_event']
        assert event['status'] == 'queued'
        prompt = await begin_return_hazards(db, session=session, combat=combat,
            owner_id=_current_turn(combat)['actor_id'], after={'include_lair_prompt': False})
        assert prompt['reactor_character_id'] == traveler.id
        staged.append(prompt['pending_reaction_id'])
        return await begin(db, session=session, combat=combat, **options)

    snapshot = await get(client, battle, 'guest-reads-shield', battle.guest)
    prompt = snapshot['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    counter = counter_choice(battle.rescuer, combat, prompt, 'counterspell', spell_slot_level=3)
    with monkeypatch.context() as patch:
        patch.setattr(boss_return, 'begin_boss_return', begin_with_retained_hazard)
        result = await post(client, battle, 'counter-opens-retained-return', '/reaction', battle.guest, counter)
    await state(db_session, battle)
    assert result['reaction_effect']['counterspelled'] and result['concentration_check']['broke']
    assert result['return_boss'] == battle.kind and not result.get('reaction_prompt')
    assert result[f'{battle.kind}_action']['awaiting_reaction']
    assert _current_turn(combat) == turn_before
    assert not command_frame(combat)
    frame = combat.grid_data[boss_return.FRAME]
    assert frame['children'] == staged
    assert frame['receipts'] == [{'key': f"reaction:{counter['pending_reaction_id']}",
        'actor_id': battle.rescuer.id, 'payload': reaction_command_payload(ReactionRequest(**counter))}]

    pending = await post(client, battle, 'original-retained-return', endpoint, battle.host, original)
    hazard = pending['reaction_prompt']
    assert hazard['pending_reaction_id'] == staged[0] and hazard['reactor_character_id'] == traveler.id
    assert await post(client, battle, 'saved-counter-still-waits', '/reaction', battle.guest, counter) == result
    decline = save_choice(traveler, combat, hazard, 'decline')
    waiting_state = await state(db_session, battle)
    await post(client, battle, 'guest-cannot-settle-host-hazard', '/reaction', battle.guest, decline, status=403)
    assert await state(db_session, battle) == waiting_state
    accepted = await post(client, battle, 'host-settles-retained-hazard', '/reaction', battle.host, decline)
    terminal = await post(client, battle, 'original-settled-retained-return', endpoint, battle.host, original)
    refreshed = await post(client, battle, 'counter-settled-retained-return', '/reaction', battle.guest, counter)
    await state(db_session, battle)

    assert not combat.grid_data.get(boss_return.FRAME) and not command_frame(combat)
    assert not any(item.get(key) for item in (terminal, refreshed, accepted) for key in WAITING)
    assert not any(item[f'{battle.kind}_action']['awaiting_reaction'] for item in (terminal, refreshed, accepted))
    assert refreshed['reaction_effect'] == result['reaction_effect']
    assert terminal['total_damage'] == 4 and enemy(battle, WIZARD)['hp_current'] == 96
    assert enemy(battle, WIZARD).get('concentration') is None
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert traveler.hp_current == 97 and combat.entity_positions[traveler.id] == position
    event = combat.grid_data[LEDGER_KEY]['casts'][cast_id]['targets'][traveler.id]['return_event']
    assert event['status'] == 'complete' and event['hazard_result']['damage'] == 3
    assert _current_turn(combat) == expected_turn
    for receipt in (terminal, refreshed, accepted):
        assert receipt['combat']['current_turn_index'] == expected_turn['index']
        assert receipt['combat']['round_number'] == expected_turn['round']
        assert receipt['combat']['turn_order'][expected_turn['index']]['character_id'] == expected_turn['actor_id']
    if end_turn_intent is not None:
        assert BOUNDARY not in turn_start_effects(combat)
        replayed_end = await post(client, battle, 'original-end-turn-terminal', '/end-turn',
            battle.host, end_turn_intent)
        assert replayed_end['next_turn_index'] == expected_turn['index']
        assert not replayed_end.get('legendary_action_prompt')
        assert await post(client, battle, 'exact-end-turn', '/end-turn', battle.host, end_turn_intent) == replayed_end
    final_state = await state(db_session, battle)
    assert await post(client, battle, 'exact-original', endpoint, battle.host, original) == terminal
    assert await post(client, battle, 'exact-counter', '/reaction', battle.guest, counter) == refreshed
    assert await post(client, battle, 'exact-hazard', '/reaction', battle.host, decline) == accepted
    assert await state(db_session, battle) == final_state
    assert battle.rolls[at:] == [(20, 12), (6, 4), (20, 1), (6, 3), (20, 1)]
