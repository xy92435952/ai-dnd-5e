"""Native Acid Splash freezes independent DEX saves and one acid pool before NPC defenses."""
from copy import deepcopy

import pytest

from api.combat.schemas import SpellConfirmRequest, SpellRollRequest
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_command_service import combat_receipt
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('entry,targets,outcome,saves,available', [
    ('spell', ['target'], 'decline', [4], ['target']),
    ('spell-roll', ['target', 'second'], 'counterspell', [4, 5], ['second']),
    ('spell', ['target', 'second'], 'decline', [4, 5], ['target', 'second']),
    ('spell-roll', ['target', 'second'], 'saved', [20, 5], ['target']),
    ('spell-roll', ['target', 'second'], 'departure', [4, 5], ['second']),
], ids=['direct-one', 'two-step-distinct-counter', 'direct-two-payments', 'successful-save-no-cost', 'one-defender-departs'])
async def test_active_acid_splash_authenticates_each_defense_before_any_injury(
        client, db_session, acid_battle, recorded_dice, entry, targets, outcome, saves, available):
    session, caster, combat, headers, body = acid_battle
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.level = 7 if outcome == 'departure' else 5
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Counterspell', *(['Banishment'] if outcome == 'departure' else [])]
    starting_slots = {'1st': 3, '3rd': 1, **({'4th': 0} if outcome == 'departure' else {})}
    caster.spell_slots = starting_slots
    enemies = deepcopy(session.game_state['enemies'])
    for enemy in enemies:
        enemy.update(char_class='Wizard', level=5, ability_scores=dict(str=10, dex=10, con=10, int=16, wis=10, cha=10),
            known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
            spell_slots={'1st': int(enemy['id'] in available)}, equipment={}, class_resources={},
            conditions=[], condition_durations={}, concentration=None)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    initial_positions = deepcopy(combat.entity_positions)
    label = f'{entry}-{len(targets)}-{outcome}'
    url = f'/game/combat/{session.id}'

    async def native(stage, route='', data=None, *, status=200):
        return await request(client, f'{label}-{stage}', url + route, headers, data, status=status)

    rng, draws = recorded_dice
    pool = [2, 3]
    original_draws = [*((20, d20) for d20 in saves), *((6, die) for die in pool)]
    rng(d20=saves, damage=pool)
    proposal = {**body, 'target_ids': targets}
    roll_key = f"spell-roll:{proposal['request_id']}"
    if entry == 'spell':
        stage = await native('direct-cast', '/spell', proposal)
        await db_session.refresh(session)
        original_roll = combat_receipt(session, roll_key).response
        confirm = {'pending_spell_id': original_roll['pending_spell_id']}
        original_route, original_payload = '/spell', proposal
    else:
        prepared = await native('original-proposal', '/spell-roll', proposal)
        assert not prepared['is_aoe'] and not draws
        confirm = {'pending_spell_id': prepared['pending_spell_id']}
        stage = await native('original-confirmation', '/spell-confirm', confirm)
        original_route, original_payload = '/spell-confirm', confirm
    await db_session.refresh(session)
    await db_session.refresh(combat)
    roll_payload = SpellRollRequest(**proposal).model_dump(exclude={
        'd20_value', 'second_d20_value', 'ray_targeting', 'spell_damage_type',
        'area_include_origin', 'area_face_offset_ft'})
    confirm_key = f"spell-confirm:{confirm['pending_spell_id']}"
    confirm_payload = SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'})
    roll_fingerprint = receipt_for(session, combat, roll_key, caster.id, roll_payload)
    confirm_fingerprint = receipt_for(session, combat, confirm_key, caster.id, confirm_payload)
    capture(f'{label}-actual-checkpoint', {
        'draws': draws, 'hp': [enemy['hp_current'] for enemy in session.game_state['enemies']],
        'slots': [enemy['spell_slots'] for enemy in session.game_state['enemies']],
        'targets': targets, 'positions': combat.entity_positions, 'roll': roll_fingerprint,
        'confirm': confirm_fingerprint, 'pending_counterspell': bool(stage.get('pending_counterspell')),
        'result_rows': stage.get('target_results'),
    })
    assert draws == original_draws and combat.entity_positions == initial_positions
    assert await native('exact-immediate-original', original_route, original_payload) == stage
    defending = [enemy for enemy, d20 in zip(targets, saves) if enemy in available and d20 < 14]
    async def rejects_invalid_ancestor(key, payload):
        await db_session.refresh(session)
        await db_session.refresh(caster)
        original_roster = deepcopy(session.game_state['enemies'])
        original_slots = dict(caster.spell_slots)
        saved = read_gameplay_state(session)
        fingerprint = saved.adjudication.combat_commands[key].fingerprint
        saved.adjudication.combat_commands[key].fingerprint = '0' * 64
        write_gameplay_state(session, saved)
        await db_session.commit()
        await native(f"invalid-{key.split(':')[0]}-ancestor", '/reaction', payload, status=409)
        await db_session.refresh(session)
        await db_session.refresh(caster)
        assert session.game_state['enemies'] == original_roster and caster.spell_slots == original_slots
        assert draws == original_draws
        saved = read_gameplay_state(session)
        saved.adjudication.combat_commands[key].fingerprint = fingerprint
        write_gameplay_state(session, saved)
        await db_session.commit()

    choices = []
    for defender in defending:
        assert stage.get('pending_counterspell') and stage.get('pending_defense') and stage.get('pending_save'), stage
        await db_session.refresh(session)
        await db_session.refresh(combat)
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['damage_key'] == 'acid_damage'
        assert window.cast_state['acid_target_id'] == defender
        pending = window.pending_snapshot
        sequence = pending['acid_sequence']
        assert sequence['phase'] == 'defenses' and sequence['targets'] == targets
        assert sequence['targets'][sequence['index']] == defender and not sequence['results']
        assert sequence['shared_damage']['raw'] == 5
        assert sequence['shared_damage']['dice']['base_roll']['rolls'] == pool
        assert pending['acid_damage']['save_result']['d20'] == saves[targets.index(defender)]
        assert not pending['acid_damage'].get('application') and not pending.get('attack_roll')
        assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 100, 100]
        payer = next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == defender)
        assert payer['spell_slots'] == {'1st': 0} and 'acid_resistance' not in payer['conditions']
        board = await native(f'{defender}-watcher')
        prompt = board['turn_states'][caster.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender and prompt['reactor_character_id'] == caster.id
        choice = counter_choice(caster, combat, prompt, 'counterspell' if outcome == 'counterspell' else 'decline',
            **({'spell_slot_level': 3} if outcome == 'counterspell' else {}))
        if outcome == 'counterspell':
            for key in (roll_key, confirm_key):
                await rejects_invalid_ancestor(key, choice)
        if choices:
            earlier_key, earlier_actor, earlier_payload = reaction_origin(choices[-1], caster.id)
            assert receipt_for(session, combat, earlier_key, earlier_actor, earlier_payload)
            await rejects_invalid_ancestor(earlier_key, choice)
        if outcome == 'departure':
            # Restore a previously concentrated Banishment through its actual
            # lifecycle. The next request still answers the original paid defense.
            await db_session.refresh(caster)
            caster.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
                target_ids=[defender], spell_level=4, cast_id='saved-acid-target-departure')
            await db_session.commit()
            assert defender not in combat.entity_positions
        stage = await native(f'{defender}-original-choice', '/reaction', choice)
        choices.append(choice)
    assert not stage.get('pending_counterspell') and not stage.get('pending_movement')
    terminal = await native('terminal-original', original_route, original_payload)
    rows = terminal['target_results']
    departed_targets = set(defending) if outcome == 'departure' else set()
    expected = [(target, d20, 0 if d20 >= 14 else 2 if target in defending and outcome == 'decline' else 5)
                for target, d20 in zip(targets, saves) if target not in departed_targets]
    assert not terminal.get('is_aoe') and not terminal.get('pending_counterspell')
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in rows] == expected
    assert terminal['dice_detail']['base_roll']['rolls'] == pool
    effects = terminal['dice_detail'].get('enemy_absorptions', [])
    reduced = {'counterspell': 5, 'decline': 2, 'departure': None}
    assert [(effect['reactor_id'], effect['original_damage'], effect.get('reduced_damage'),
             effect['counterspelled'], effect['cancelled']) for effect in effects] == [
        (defender, 5, reduced[outcome], outcome == 'counterspell', outcome == 'departure') for defender in defending]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    for defender, child in zip(defending, choices):
        receipt_for(session, combat, *reaction_origin(child, caster.id))
        replay = await native(f"{child['target_id']}-exact-terminal-choice", '/reaction', child)
        assert not replay.get('pending_counterspell')
        assert replay['reaction_effect']['reactor_id'] == defender and replay['reaction_effect']['acid_target_id'] == defender
    assert await native('exact-terminal-original', original_route, original_payload) == terminal
    layout = {enemy['id']: enemy for enemy in session.game_state['enemies']}
    damage_by_id = {target: amount for target, _, amount in expected}
    assert [layout[key]['hp_current'] for key in layout] == [100 - damage_by_id.get(key, 0) for key in layout]
    assert [layout[key]['spell_slots']['1st'] for key in layout] == [
        int(key in available and key not in defending) for key in layout]
    assert combat.entity_positions == {key: point for key, point in initial_positions.items() if key not in departed_targets}
    assert all(is_banished(layout[target]) for target in departed_targets)
    assert caster.spell_slots == {**starting_slots, '3rd': int(outcome != 'counterspell')}
    assert draws == original_draws and not read_gameplay_state(session).adjudication.instant_counter_windows
