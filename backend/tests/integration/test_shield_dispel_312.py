"""Resolve Dispel Magic against an actual paid fourth-level Shield."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_enemy_shield_187 import enemy, request, snapshot
from tests.integration.test_spell_hit_shield import choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('owner', ['player', 'enemy'])
@pytest.mark.parametrize('cast_level,check_die,ended', [
    (3, 9, False), (3, 10, True), (4, None, True)
], ids=['below-dc', 'meets-dc', 'same-level'])
async def test_dispel_a_paid_upcast_shield(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, owner, cast_level, check_die, ended):
    session, attacker, combat, host_headers, _, ward = shield_battle
    dispeller = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    probe = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    dispeller.char_class, dispeller.subclass, dispeller.level = 'Wizard', None, 7
    dispeller.ability_scores = {**dispeller.ability_scores, 'int': 18}
    dispeller.derived = calc_derived('Wizard', 7, dispeller.ability_scores)
    dispeller.known_spells = dispeller.prepared_spells = ['Dispel Magic']
    dispeller.spell_slots = {'3rd': 1, '4th': 1}
    probe.cantrips = ['Fire Bolt']
    rows = combat.turn_order
    combat.turn_order = [rows[0], {'character_id': dispeller.id}, {'character_id': probe.id}, *rows[1:]]
    combat.entity_positions = {**combat.entity_positions, dispeller.id: {'x': 4, 'y': 6},
                               probe.id: {'x': 5, 'y': 7}}
    guest_headers = None
    if owner == 'player':
        guest = User(username=f'dispel-shield-{uuid4().hex[:8]}', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        session.is_multiplayer, session.host_user_id = True, attacker.user_id
        ward.user_id, ward.is_player, ward.level = guest.id, True, 7
        ward.known_spells = ward.prepared_spells = ['Shield']
        ward.spell_slots = {'1st': 2, '4th': 1}
        set_character_control(session, ward, user_id=guest.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db_session.add_all([
            SessionMember(session_id=session.id, user_id=attacker.user_id, character_id=attacker.id,
                role='host', last_seen_at=now),
            SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id,
                role='player', last_seen_at=now),
        ])
        target_id = ward.id
        guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    else:
        shield_enemy, = session.game_state['enemies']
        shield_enemy = {**shield_enemy, 'char_class': 'Wizard', 'level': 7, 'known_spells': ['Shield'],
            'prepared_spells': ['Shield'], 'spell_slots': {'4th': 1}, 'equipment': {},
            'conditions': [], 'condition_durations': {}, 'class_resources': {},
            'derived': {**shield_enemy['derived'], 'ac': 15}}
        session.game_state = {**session.game_state, 'enemies': [shield_enemy]}
        target_id = shield_enemy['id']
        combat.entity_positions = {**combat.entity_positions, target_id: {'x': 7, 'y': 5}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    set_dice, dice = recorded_dice
    set_dice(d20=[10, *([] if check_die is None else [check_die]), 10], damage=[3, 3, 3])

    async def spell(caster, name, level):
        body = await combat_turn_intent(session.id, {'caster_id': caster.id, 'spell_name': name,
            'spell_level': level, 'target_ids': [target_id]})
        prepared = await request(client, name+' draft', url+'/spell-roll', host_headers, body)
        intent = {'pending_spell_id': prepared['pending_spell_id']}
        return intent, await request(client, name+' apply', url+'/spell-confirm', host_headers, intent)

    async def end_turn(next_index):
        intent = await combat_turn_intent(session.id)
        result = await request(client, 'end turn', url+'/end-turn', host_headers, intent)
        assert result['next_turn_index'] == next_index

    root, first = await spell(attacker, 'Fire Bolt', 0)
    shield_intent = receipt = None
    if guest_headers is not None:
        assert first['pending_defense'] and first['reaction_prompt'] is None
        board = await request(client, 'guest Shield prompt', url, guest_headers)
        prompt = board['turn_states'][target_id]['pending_attack_reaction']
        shield_intent = {**choice(ward, combat, prompt), 'spell_slot_level': 4}
        await request(client, 'host not the ward', url+'/reaction', host_headers, shield_intent, status=403)
        shield = await request(client, 'guest paid Shield', url+'/reaction', guest_headers, shield_intent)
        assert shield['reaction_effect']['hit_blocked'] and shield['reaction_effect']['slot_level'] == 4
        await db_session.refresh(session)
        receipt_key = f"reaction:{shield_intent['pending_reaction_id']}"
        receipt = combat_receipt(session, receipt_key)
        original = await request(client, 'original Fire Bolt result', url+'/spell-confirm', host_headers, root)
    else:
        original = first
    assert original['damage'] == 0 and dice == [(20, 10)]

    def target_state(game):
        if guest_headers is not None:
            slots, _, durations = game['actors'][target_id]
            return slots, durations
        target = enemy(game, target_id)
        return target['spell_slots'], target['condition_durations']

    await end_turn(1)
    before = await snapshot(db_session, session, combat, attacker, dispeller, probe, ward)
    spent, active = target_state(before)
    assert spent == ({'1st': 2, '4th': 0} if guest_headers is not None else {'4th': 0})
    assert active['shield_spell']['spell_level'] == 4 and before['turn_states'][target_id]['reaction_used']

    dispel, result = await spell(dispeller, 'Dispel Magic', cast_level)
    rolls_after_dispel = [(20, 10), *([] if check_die is None else [(20, check_die)])]
    assert dice == rolls_after_dispel
    result_sources = result['dice_detail']['dispel_results']
    assert len(result_sources) == 1
    shield_source, = result_sources
    assert (shield_source['spell_name'], shield_source['spell_level'], shield_source['status']) == (
        'Shield', 4, 'ended' if ended else 'failed')
    if check_die is None:
        assert shield_source['check'] is None
    else:
        check = shield_source['check']
        assert (check['dc'], check['d20'], check['modifier'], check['feature_bonus'], check['total'],
            check['success']) == (14, check_die, 4, 0, check_die + 4, ended)
    board = await request(client, 'reload after Dispel', url, host_headers)
    assert ('shield_spell' in board['entities'][target_id]['conditions']) != ended
    after = await snapshot(db_session, session, combat, attacker, dispeller, probe, ward)
    assert target_state(after) == (spent, {} if ended else active)
    assert after['turn_states'][target_id]['reaction_used'] and after['turn_states'][dispeller.id]['action_used']
    assert dispeller.spell_slots == ({'3rd': 0, '4th': 1} if cast_level == 3 else {'3rd': 1, '4th': 0})

    await end_turn(2)
    probe_intent, tested = await spell(probe, 'Fire Bolt', 0)
    attack = tested['dice_result']['attack']
    assert (attack['target_ac'], attack['hit']) == ((15, True) if ended else (20, False))
    assert tested['damage'] == (9 if ended else 0)
    assert not tested.get('pending_defense') and 'reaction_prompt' in tested and tested['reaction_prompt'] is None
    expected = [*rolls_after_dispel, (20, 10), *([(10, 3)] * 3 if ended else [])]
    assert dice == expected

    final_state = await snapshot(db_session, session, combat, attacker, dispeller, probe, ward)
    for label, intent, expected_result in [
        ('original protected attack', root, original), ('Dispel', dispel, result), ('later attack', probe_intent, tested)
    ]:
        replay = await request(client, label+' replay', url+'/spell-confirm', host_headers, intent)
        assert replay == expected_result
    if shield_intent:
        replay = await request(client, 'original Shield replay', url+'/reaction', guest_headers, shield_intent)
        assert replay == shield
        await db_session.refresh(session)
        assert combat_receipt(session, receipt_key) == receipt
    assert await snapshot(db_session, session, combat, attacker, dispeller, probe, ward) == final_state
    assert dice == expected
