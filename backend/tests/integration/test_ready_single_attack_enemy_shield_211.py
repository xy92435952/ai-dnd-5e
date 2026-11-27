"""Native Ready attack spells preserve their own outcomes when an enemy casts Shield."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReadyActionRequest
from models import SessionMember, User
from services import combat_chill_touch_service as chill, ray_of_frost_service as frost
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


FIRST = {'x': 7, 'y': 5}
LAST = {'x': 6, 'y': 5}
SPELLS = {
    'frost': ('Ray of Frost', 'ray-of-frost', 0, [3, 4]),
    'chill': ('Chill Touch', 'chill-touch', 0, [3, 4]),
    'orb': ('Chromatic Orb', 'chromatic-orb', 1, [2, 3, 4]),
}


def check_effects(enemy, spell, applied, caster_id, token):
    if applied and spell == 'frost':
        slow, = frost.sources(enemy)
        assert slow['caster_id'] == caster_id and slow['ray_frost_clock']['applied_turn_token'] == token
        assert frost.speed_reduction(enemy) == 10
    else:
        assert not frost.sources(enemy)
    if applied and spell == 'chill':
        effect, = chill.sources(enemy)
        assert effect['caster_id'] == caster_id
        assert effect['chill_touch_clock']['applied_turn_token'] == token
        assert chill.healing_blocked(enemy)
    else:
        assert not chill.sources(enemy)


@pytest.mark.integration
@pytest.mark.parametrize('spell,mode', [
    ('frost', 'decline'), ('frost', 'counterspell'), ('frost', 'exhausted'),
    ('frost', 'miss'), ('frost', 'critical'),
    ('chill', 'decline'), ('chill', 'counterspell'), ('orb', 'decline'), ('orb', 'counterspell'),
], ids=['frost-decline', 'frost-counter', 'frost-no-slot', 'frost-miss', 'frost-critical',
        'chill-decline', 'chill-counter', 'orb-decline', 'orb-counter'])
async def test_native_ready_attack_preserves_damage_riders_and_original_shield_receipts(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, spell, mode):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'generic-ready-{spell}-{mode}'
    if directory := os.environ.get('C211_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    name, slug, level, normal_damage = SPELLS[spell]
    paid = mode in {'decline', 'counterspell'}
    countered = mode == 'counterspell'
    orb = spell == 'orb'
    guest = orb and countered
    expires = spell == 'frost' and mode == 'exhausted'
    slot = int(mode != 'exhausted')
    attack_die = {'miss': 5, 'critical': 20}.get(mode, 10)
    damage_dice = normal_damage * (2 if mode == 'critical' else 1)
    successful_hit = mode not in {'decline', 'miss'}
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for wizard in (caster, observer):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        wizard.class_resources, wizard.equipment = {}, {}
    caster.known_spells = caster.prepared_spells = [name] if orb else []
    caster.cantrips, caster.spell_slots = ([], {'1st': 2}) if orb else ([name], {})
    if orb:
        caster.equipment = {'gear': [{'name': 'Identified diamond', 'material_kind': 'diamond',
            'material_value_cp': 5000, 'quantity': 1}]}
    equipment = deepcopy(caster.equipment)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.cantrips, observer.spell_slots = [], {'3rd': 1}
    counter_headers = headers
    if guest:
        member = User(id=str(uuid4()), username=f'orb-211-{uuid4().hex[:8]}', password_hash='unused')
        db_session.add(member)
        await db_session.flush()
        session.is_multiplayer, session.host_user_id = True, caster.user_id
        observer.user_id, observer.is_player = member.id, True
        set_character_control(session, observer, user_id=member.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db_session.add_all([
            SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
                          role='host', last_seen_at=now),
            SessionMember(session_id=session.id, user_id=member.id, character_id=observer.id,
                          role='player', last_seen_at=now),
        ])
        counter_headers = {'Authorization': f'Bearer {create_token(member.id, member.username)}'}
        combat.turn_order = [{**entry, 'is_player': True} if entry['character_id'] == observer.id else entry
                             for entry in combat.turn_order]
    else:
        set_character_control(session, observer, user_id=session.user_id)
    witness = None
    if expires:
        witness = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
        combat.turn_order = [entry for entry in combat.turn_order if entry['character_id'] != witness.id] + [
            {'character_id': witness.id, 'name': witness.name, 'is_player': True}]
    enemies = deepcopy(session.game_state['enemies'])
    target = enemies[0]
    target.update(name='Moving Shield Wizard', char_class='Wizard', level=5, ability_scores=scores, size='Medium',
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, equipment={},
        class_resources={}, conditions=[], condition_durations={}, concentration=None)
    target['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5},
        **({witness.id: {'x': 16, 'y': 8}} if witness else {})}
    combat.current_turn_index, combat.grid_data = 0, {}
    await db_session.commit()

    async def raw(action, path, body=None, *, auth=headers, status=200):
        return await request(client, f'{label}-{action}', url+path, auth, body, status=status)

    rng, rolls = recorded_dice
    rng(d20=[attack_die], damage=damage_dice)
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': name, 'spell_level': level,
        **({'spell_damage_type': 'cold'} if orb else {})})
    declared = await raw('actual-ready', '/ready-action', ready)
    hold = await saved(db_session, session, combat, caster, observer)
    declaration = hold['turns'][caster.id]['ready_action']
    assert ready_spell_concentration_matches(declaration, caster.concentration)
    assert declaration['spell_identity']['spell_id'] == f'5e_2014:spell:{slug}'
    if orb:
        assert declaration['single_cast_snapshot']['spell']['name_en'] == 'Chromatic Orb'
        assert caster.spell_slots == {'1st': 1} and caster.equipment == equipment
    else:
        assert declaration['cantrip_casting']['spell_attack_bonus'] == 6
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used'] and not rolls
    for index in (1, 2):
        actor_headers = headers if index == 1 else counter_headers
        ended = await raw(f'end-before-ai-{index}', '/end-turn', await combat_turn_intent(session.id), auth=actor_headers)
        assert ended['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await raw('original-ai', '/ai-turn', ai)
    prompt = opening['reaction_prompt']
    assert opening['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert prompt['reactor_character_id'] == caster.id and prompt['target_id'] == 'target'
    start = await saved(db_session, session, combat, caster, observer)
    assert start['enemy']['hp_current'] == 100 and start['positions']['target'] == FIRST
    assert start['turns']['target']['movement_used'] == 1 and not rolls and planner.await_count == 1
    move = MoveRequest.model_validate(movement_frame(combat, 'target', 0)['request'])
    assert move.entity_id == 'target' and move.expected_turn_token == ai['expected_turn_token']
    assert move.combat_id == combat.id and move.request_id == start['turns']['target']['ai_attack_continuation']['movement']['request_id']
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id='target', combat=combat)
    assert sight['distance_ft'] == 55 and sight['can_counterspell']
    assert not resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)['can_counterspell']
    # Verify the target's actual resource eligibility before the authoritative d20.
    assert enemy_shield_payment_choice(session, combat, start['enemy'],
        {'d20': 10, 'attack_total': 16, 'target_ac': 15, 'hit': True}) == (('1st', 1) if slot else None)
    release = ready_choice(caster, combat, prompt, 'ready_spell')
    if guest:
        await raw('guest-cannot-release', '/reaction', release, auth=counter_headers, status=403)
        assert await saved(db_session, session, combat, caster, observer) == start and not rolls
    stage = await raw('actual-release', '/reaction', release)
    assert await raw('release-current-replay', '/reaction', release) == stage
    observed = await saved(db_session, session, combat, caster, observer)
    native, = stage['movement_result']['ready_action_results']
    attack = native['attack_result']
    assert attack['d20'] == attack_die and attack['attack_total'] == attack_die + 6
    assert attack['hit'] is (mode != 'miss')
    assert observed['turns'][caster.id]['reaction_used'] and caster.concentration is None
    origins = [
        (f"ready:{ready['request_id']}", caster.id, ReadyActionRequest(**ready).model_dump(exclude_none=True)),
        (f'move:{move.request_id}', 'target', move_command_payload(move)),
        reaction_origin(release, caster.id),
    ]
    signatures = {key: receipt_for(session, combat, key, actor, body) for key, actor, body in origins}
    opening_facts = {'hp': observed['enemy']['hp_current'], 'slots': observed['enemy']['spell_slots'],
        'position': observed['positions']['target'], 'movement_used': observed['turns']['target']['movement_used'],
        'dice': list(rolls), 'attack': attack, 'fingerprints': signatures,
        'frost_sources': frost.sources(observed['enemy']), 'chill_sources': chill.sources(observed['enemy']),
        'pending_counterspell': bool(stage.get('pending_counterspell')),
        'pending_movement': bool(stage.get('pending_movement'))}
    capture(f'{label}-observed', opening_facts)

    child = None
    if paid:
        assert opening_facts['pending_counterspell'] and opening_facts['pending_movement'], opening_facts
        assert opening_facts['hp'] == 100 and opening_facts['slots'] == {'1st': 0}
        assert opening_facts['position'] == FIRST and opening_facts['movement_used'] == 1
        assert attack['target_ac'] == 15 and rolls == [(20, 10)] and native['damage'] == 0
        check_effects(observed['enemy'], spell, False, caster.id, ai['expected_turn_token'])
        assert observed['turns']['target']['reaction_used'] and observed['ally_slots'] == {'3rd': 1}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        signatures[ai_key] = receipt_for(session, combat, ai_key, 'target', ai)
        waiting = await raw('original-ai-waiting', '/ai-turn', ai)
        assert waiting['pending_counterspell'] and waiting['pending_movement']
        assert await raw('original-ai-waiting-replay', '/ai-turn', ai) == waiting
        board = await raw('counter-board', '', auth=counter_headers)
        shield = board['turn_states'][observer.id]['pending_spell_reaction']
        assert shield['caster_id'] == 'target' and shield['reactor_character_id'] == observer.id and shield['spell_level'] == 1
        child = counter_choice(observer, combat, shield, mode, **({'spell_slot_level': 3} if countered else {}))
        await raw('wrong-shield-caster', '/reaction', {**child, 'target_id': 'backup'}, auth=counter_headers, status=409)
        if guest:
            assert shield['pending_reaction_id'] not in str(stage) and shield['pending_reaction_id'] not in str(waiting)
            await raw('host-cannot-counter', '/reaction', child, status=403)
        assert await saved(db_session, session, combat, caster, observer) == observed and rolls == [(20, 10)]
        if guest:
            for index, (key, fingerprint) in enumerate(signatures.items()):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                corrupt = await saved(db_session, session, combat, caster, observer)
                await raw(f'changed-origin-{index}', '/reaction', child, auth=counter_headers, status=409)
                assert await saved(db_session, session, combat, caster, observer) == corrupt and rolls == [(20, 10)]
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, state)
                await db_session.commit()
        done = await raw('actual-shield-choice', '/reaction', child, auth=counter_headers)
        effect = done['reaction_effect']
        assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st'
        assert effect['hit_blocked'] is not countered and effect['counterspelled'] is countered
        if countered:
            fee, = [entry for entry in effect['counterspell_events'] if entry['kind'] == 'paid']
            assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(child, observer.id))
    else:
        assert not opening_facts['pending_counterspell'] and not opening_facts['pending_movement']
        assert not observed['turns']['target'].get('reaction_used') and opening_facts['slots'] == {'1st': slot}
        done = stage
    assert not done.get('pending_movement') and not done.get('pending_counterspell')
    ready_result = await raw('terminal-original-release', '/reaction', release)
    finished, = ready_result['movement_result']['ready_action_results']
    total = sum(damage_dice) if successful_hit else 0
    expected_rolls = [(20, attack_die)] + ([(8, value) for value in damage_dice] if successful_hit else [])
    assert finished['damage'] == total and rolls == expected_rolls
    assert finished['attack_result']['d20'] == attack_die and finished['attack_result']['attack_total'] == attack_die + 6
    assert finished['attack_result']['target_ac'] == (20 if mode == 'decline' else 15)
    if orb and successful_hit:
        assert finished['dice_detail']['damage_type'] == 'cold'
    after_release = await saved(db_session, session, combat, caster, observer)
    assert after_release['enemy']['hp_current'] == 100 - total and after_release['positions']['target'] == LAST
    assert after_release['turns']['target']['movement_used'] == 2
    check_effects(after_release['enemy'], spell, successful_hit, caster.id, ai['expected_turn_token'])
    assert after_release['ally_slots'] == {'3rd': int(not countered)}
    assert caster.spell_slots == ({'1st': 1} if orb else {}) and caster.equipment == equipment
    capture(f'{label}-terminal', {'hp': after_release['enemy']['hp_current'], 'damage': total, 'dice': list(rolls),
        'position': after_release['positions']['target'], 'movement_used': after_release['turns']['target']['movement_used'],
        'frost_sources': frost.sources(after_release['enemy']), 'chill_sources': chill.sources(after_release['enemy']),
        'observer_slots': after_release['ally_slots'], 'planner_calls': planner.await_count})
    if paid or expires:
        ai_complete = await raw('finish-original-ai', '/ai-turn', ai)
        assert not ai_complete.get('pending_movement') and not ai_complete.get('pending_counterspell')
        final = await saved(db_session, session, combat, caster, observer)
    else:
        final = after_release
    original_commands = [('declaration', '/ready-action', ready, headers, declared),
                         ('release', '/reaction', release, headers, None)]
    if child:
        original_commands.extend([('shield', '/reaction', child, counter_headers, None),
                                  ('ai', '/ai-turn', ai, headers, ai_complete)])
    for item, route, body, user, prior in original_commands:
        first = await raw(f'terminal-{item}-first', route, body, auth=user)
        assert not first.get('pending_movement') and not first.get('pending_counterspell')
        if prior is not None:
            assert first == prior
        assert await raw(f'terminal-{item}-again', route, body, auth=user) == first
    assert await saved(db_session, session, combat, caster, observer) == final
    assert rolls == expected_rolls and planner.await_count == 1
    if expires:
        assert combat.turn_order[combat.current_turn_index]['character_id'] == witness.id
        check_effects(final['enemy'], 'frost', True, caster.id, ai['expected_turn_token'])
        closed = await raw('actual-witness-turn-end', '/end-turn', await combat_turn_intent(session.id))
        assert closed['next_turn_index'] == 0
        expiry = await saved(db_session, session, combat, caster, observer)
        assert expiry['enemy']['hp_current'] == 93 and not frost.sources(expiry['enemy'])
        assert not expiry['turns']['target'].get('ray_frost_speed_reduction')
        assert rolls == expected_rolls and planner.await_count == 1
        capture(f'{label}-expiry', {'caster': caster.id, 'turn_token': turn_token(combat),
            'frost_sources': frost.sources(expiry['enemy']), 'hp': expiry['enemy']['hp_current'], 'dice': list(rolls)})
