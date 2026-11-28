"""Carry a retained boss return through a distinct hazard on the next turn."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services import combat_banishment_return_boss_service as boss_return
from services.character_control_service import set_character_control
from services.combat_banishment_return_command_service import command_frame
from services.combat_banishment_return_hazard_service import _current_turn, begin_return_hazards
from services.combat_banishment_service import LEDGER_KEY, begin_banishment
from services.combat_legendary_turn_boundary_service import BOUNDARY
from services.combat_turn_start_effect_service import turn_start_effects
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authored_boss_npc_shield_332 import WIZARD, WAITING, open_attack, prepare
from tests.integration.test_boss_feather_fall_179 import enemy, get, native_boss, post, state, upload_env  # noqa: F401
from tests.integration.test_indomitable_hazards import choice as save_choice
from tests.integration.test_long_casting_counterspell import choice as counter_choice


@pytest.mark.integration
@pytest.mark.parametrize(('native_boss', 'legacy'), [('two-falls', False), ('two-falls', True)],
    indirect=['native_boss'], ids=['legendary', 'legendary-legacy'])
async def test_retained_return_resumes_all_receipts_through_the_next_turn_hazard(
        client, db_session, native_boss, monkeypatch, legacy):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    session, combat, traveler = battle.session, battle.combat, battle.peer
    enemies = deepcopy(session.game_state['enemies'])
    next(actor for actor in enemies if actor['id'] == WIZARD)['concentration'] = 'Banishment'
    traveler.level = 9
    traveler.class_resources = {'indomitable_remaining': 1}
    successor = Character(id=str(uuid4()), session_id=session.id, user_id=battle.ward.user_id,
        name='Next-turn ward', race='Human', char_class='Fighter', level=9,
        hp_current=100, is_player=False, ability_scores=deepcopy(battle.ward.ability_scores),
        derived=deepcopy(battle.ward.derived), class_resources={'indomitable_remaining': 1})
    db_session.add(successor)
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [*session.game_state.get('companion_ids', []), successor.id]}
    set_character_control(session, successor, user_id=battle.ward.user_id)
    position = {'x': 18, 'y': 9, 'z': 20}
    combat.entity_positions = {**combat.entity_positions, successor.id: position}
    next_index = combat.current_turn_index + 1
    order = list(combat.turn_order)
    order.insert(next_index, {'character_id': successor.id, 'name': successor.name,
        'initiative': order[next_index - 1]['initiative'], 'is_player': True, 'is_enemy': False})
    combat.turn_order = order
    traveler_position = combat.entity_positions[traveler.id]
    traveler_tile = f"{traveler_position['x']}_{traveler_position['y']}"
    successor_tile = f"{position['x']}_{position['y']}"
    trap = {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}
    combat.grid_data = {**combat.grid_data, traveler_tile: {**trap, 'label': 'Return hazard'},
        successor_tile: {**trap, 'label': 'Next turn hazard'}}
    cast_id = 'b334-npc-banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=WIZARD,
        target_ids=[traveler.id], spell_level=4, cast_id=cast_id)
    await db_session.commit()
    battle.queues[20].extend([1, 1, 1])
    battle.queues[6].extend([3, 5])

    endpoint, original, opened, at = await open_attack(client, db_session, battle)
    assert opened['pending_counterspell'] and not combat.grid_data.get(boss_return.FRAME)
    before = _current_turn(combat)
    boundary = turn_start_effects(combat)[BOUNDARY]
    assert boundary['window_id'] == original['window_id'] and boundary['next_actor'] == successor.id
    end_turn = {key: value for key, value in boundary['origin']['payload'].items() if key != 'kind'}

    begin = boss_return.begin_boss_return
    staged = []

    async def begin_with_retained_hazard(db, *, session, combat, **options):
        # Exercise the retained-prompt branch by starting the real queued arrival
        # hazard before begin_boss_return selects its continuation shape.
        assert not command_frame(combat)
        event = combat.grid_data[LEDGER_KEY]['casts'][cast_id]['targets'][traveler.id]['return_event']
        assert event['status'] == 'queued'
        prompt = await begin_return_hazards(db, session=session, combat=combat,
            owner_id=before['actor_id'], after={'include_lair_prompt': False})
        assert prompt['reactor_character_id'] == traveler.id
        staged.append(prompt['pending_reaction_id'])
        return await begin(db, session=session, combat=combat, **options)

    view = await get(client, battle, 'guest-reads-shield', battle.guest)
    prompt = view['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    counter = counter_choice(battle.rescuer, combat, prompt, 'counterspell', spell_slot_level=3)
    with monkeypatch.context() as patch:
        patch.setattr(boss_return, 'begin_boss_return', begin_with_retained_hazard)
        countered = await post(client, battle, 'counter-opens-retained-return', '/reaction', battle.guest, counter)
    await state(db_session, battle)
    assert countered['reaction_effect']['counterspelled'] and countered['concentration_check']['broke']
    assert _current_turn(combat) == before and not command_frame(combat)
    assert combat.grid_data[boss_return.FRAME]['children'] == staged
    assert (await post(client, battle, 'end-turn-still-deferred', '/end-turn', battle.host,
        end_turn))['next_turn_index'] == before['index']
    returning = await post(client, battle, 'boss-replays-return', endpoint, battle.host, original)
    first_prompt = returning['reaction_prompt']
    assert first_prompt['pending_reaction_id'] == staged[0] and first_prompt['reactor_character_id'] == traveler.id
    first = save_choice(traveler, combat, first_prompt, 'decline')
    carried = await post(client, battle, 'settle-return-and-open-next', '/reaction', battle.host, first)
    next_boss = await post(client, battle, 'boss-replays-next-hazard', endpoint, battle.host, original)
    next_end = await post(client, battle, 'end-replays-next-hazard', '/end-turn', battle.host, end_turn)
    await state(db_session, battle)
    await db_session.refresh(successor)
    assert traveler.hp_current == 97 and successor.hp_current == 100
    assert _current_turn(combat) == {'round': before['round'], 'index': next_index, 'actor_id': successor.id}
    assert BOUNDARY not in turn_start_effects(combat) and not combat.grid_data.get(boss_return.FRAME)
    second_prompt = next_boss['reaction_prompt']
    second_id = second_prompt['pending_reaction_id']
    assert second_id != staged[0] and second_prompt['reactor_character_id'] == successor.id
    assert next_end['reaction_prompt']['pending_reaction_id'] == second_id
    assert carried['reaction_prompt']['pending_reaction_id'] == second_id
    guest_counter = await post(client, battle, 'guest-replays-counter-during-next-hazard', '/reaction',
        battle.guest, counter)
    assert not guest_counter.get('reaction_prompt')
    second = save_choice(successor, combat, second_prompt, 'decline')
    waiting_state = await state(db_session, battle)
    await post(client, battle, 'guest-cannot-settle-next-hazard', '/reaction', battle.guest, second, status=403)
    assert await state(db_session, battle) == waiting_state
    if legacy:
        # Earlier saves kept the same second prompt in these child receipts
        # but omitted the copied turn-start hazard summary.
        game = read_gameplay_state(session)
        for command in (counter, first):
            record = game.adjudication.combat_commands[f"reaction:{command['pending_reaction_id']}"]
            assert record.response['reaction_prompt']['pending_reaction_id'] == second_id
            assert record.response['turn_start_hazard']['pending_reaction_id'] == second_id
            record.response = {key: value for key, value in record.response.items() if key != 'turn_start_hazard'}
        write_gameplay_state(session, game)
        await db_session.commit()

    settled = await post(client, battle, 'settle-next-hazard', '/reaction', battle.host, second)
    assert not settled.get('reaction_prompt') and not settled['pending_save']
    assert settled['turn_start_hazard']['hp_after'] == 95
    await state(db_session, battle)
    await db_session.refresh(successor)
    assert _current_turn(combat) == {'round': before['round'], 'index': next_index, 'actor_id': successor.id}
    assert traveler.hp_current == 97 and successor.hp_current == 95
    assert traveler.class_resources['indomitable_remaining'] == successor.class_resources['indomitable_remaining'] == 1
    assert enemy(battle, WIZARD)['hp_current'] == 96
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 0}
    uses = enemy(battle, battle.source_id)['legendary_action_uses_remaining']
    assert uses == 1
    assert battle.rolls[at:] == [(20, 12), (6, 4), (20, 1), (6, 3), (20, 1), (6, 5), (20, 1)]

    settled_state = await state(db_session, battle)
    commands = {'end-turn': ('/end-turn', battle.host, end_turn),
        'legendary': (endpoint, battle.host, original), 'counter': ('/reaction', battle.guest, counter),
        'return-hazard': ('/reaction', battle.host, first), 'next-hazard': ('/reaction', battle.host, second)}
    replays = {}
    for label, (path, headers, cmd) in commands.items():
        result = await post(client, battle, 'terminal-' + label, path, headers, cmd)
        replays[label] = result
        assert await post(client, battle, 'exact-' + label, path, headers, cmd) == result
    assert await state(db_session, battle) == settled_state
    await db_session.refresh(successor)
    assert successor.hp_current == 95 and successor.class_resources['indomitable_remaining'] == 1
    assert replays['next-hazard'] == settled
    assert replays['counter']['reaction_effect'] == countered['reaction_effect']
    assert replays['legendary']['total_damage'] == 4
    stale = {}
    for label, receipt in replays.items():
        problems = [field for field in (*WAITING, 'awaiting_reaction') if receipt.get(field)]
        if (receipt.get('turn_start_hazard') or {}).get('hp_after') != 95:
            problems.append('turn_start_hazard')
        for field in ('legendary_action', 'special_action', 'dice_result'):
            if (receipt.get(field) or {}).get('awaiting_reaction'):
                problems.append(f"{field}.awaiting_reaction ({receipt[field].get('type')})")
        if problems:
            stale[label] = problems
    assert not stale, stale
