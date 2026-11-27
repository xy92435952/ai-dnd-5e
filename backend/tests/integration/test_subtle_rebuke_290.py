"""Native post-hit Rebuke protects its original attack and paid damage defense."""
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from services.hellish_rebuke_service import INFERNAL_REBUKE_USED
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['ordinary-infernal', 'subtle-infernal', 'subtle-slot'])
async def test_real_weapon_hit_keeps_rebuke_source_and_npc_damage_defense(
        client, db_session, incoming_battle, recorded_dice, mode):
    session, hero, combat, host, plan = incoming_battle
    subtle = mode != 'ordinary-infernal'
    infernal = mode != 'subtle-slot'
    hero.char_class, hero.subclass, hero.level = 'Sorcerer', 'Draconic Bloodline', 7
    hero.race = 'Tiefling' if infernal else 'Human'
    hero.known_spells = [] if infernal else ['Hellish Rebuke']
    hero.prepared_spells, hero.concentration = [], None
    hero.ability_scores = {**hero.ability_scores, 'cha': 14}
    hero.derived = {**hero.derived, 'spell_save_dc': 19, 'ability_modifiers': {'cha': 2}}
    hero.spell_slots = {'1st': 2, '2nd': 1, '3rd': 1}
    hero.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 7}
    hero.conditions = ['silenced'] if subtle else []
    hero.equipment = ({'weapons': [{'name': 'Dagger', 'equipped': True}],
        'gear': [{'name': 'Torch', 'held': True}]} if subtle else {})
    npc, = deepcopy(session.game_state['enemies'])
    npc.update(multiattack=1, char_class='Wizard', level=5, equipment={},
        known_spells=['Counterspell', 'Absorb Elements'], prepared_spells=['Counterspell', 'Absorb Elements'],
        spell_slots={'1st': 1, '3rd': 1})
    session.game_state = {**session.game_state, 'enemies': [npc]}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5}}
    observer, guest = (await add_counter_guest(db_session, session, combat, hero, position=17)
        if mode == 'subtle-infernal' else (None, None))
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[12, 1], damage=[4, 3, 4, 5])
    url = f'/game/combat/{session.id}'
    attack = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    hit = await request(client, mode + '-weapon', url + '/ai-turn', host, attack)
    assert hit['damage'] == 4 and hit['target_new_hp'] == 26 and hit['attack_result']['d20'] == 12
    assert hit['reaction_prompt']['resolution_stage'] == 'after_damage'
    live = await request(client, mode + '-get', url, host)
    pending = live['turn_states'][hero.id]['pending_attack_reaction']
    assert pending['pending_reaction_id'] == hit['reaction_prompt']['pending_reaction_id']
    source = 'infernal_legacy' if infernal else None
    options = {item.get('metamagic') for item in pending['options']
        if item['type'] == 'hellish_rebuke' and item.get('spell_slot_level') == 2
        and item.get('rebuke_source') == source}
    assert options == ({'subtle'} if subtle else {None, 'subtle'})
    assert rolls == [(20, 12), (6, 4)]
    await request(client, mode + '-fresh-attack-replay', url + '/ai-turn', host, attack)
    assert rolls == [(20, 12), (6, 4)]

    ordinary = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': npc['id'],
        'reaction_type': 'hellish_rebuke', 'pending_reaction_id': pending['pending_reaction_id'], 'spell_slot_level': 2}
    if source:
        ordinary['rebuke_source'] = source
    cast = {**ordinary, 'metamagic': 'subtle'} if subtle else ordinary
    if subtle:
        await request(client, mode + '-wrong-ordinary', url + '/reaction', host, ordinary, status=409)
        await refresh(db_session, hero, combat)
        assert hero.spell_slots == {'1st': 2, '2nd': 1, '3rd': 1} and hero.class_resources['sorcery_points'] == 7
        assert not hero.class_resources.get(INFERNAL_REBUKE_USED)
        assert not get_turn_state(combat, hero.id).get('reaction_used')
    paid = await request(client, mode + '-cast', url + '/reaction', host, cast)

    expected_dice = [(20, 12), (6, 4)]
    if subtle:
        expected_dice += [(10, 3), (10, 4), (10, 5), (20, 1)]
        if observer is not None:
            assert paid['pending_counterspell'] and paid.get('reaction_prompt') is None
            await refresh(db_session, session, combat)
            enemy = session.game_state['enemies'][0]
            assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 0, '3rd': 1}
            window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
            assert window.caster_id == npc['id'] and window.stack[0].metamagic is None
            assert window.cast_state['rebuke']['payment']['metamagic'] == 'subtle'
            assert window.pending_snapshot['damage_roll']['rolls'] == [3, 4, 5]
            assert window.pending_snapshot['save']['dc'] == 13
            assert await request(client, mode + '-waiting-replay', url + '/reaction', host, cast) == paid
            prompt = await guest_prompt(client, mode + '-guest-child', url, guest, observer, npc['id'])
            child = choice(observer, combat, prompt, 'decline')
            resolved = await request(client, mode + '-allow-absorb', url + '/reaction', guest, child)
            assert not resolved.get('pending_counterspell')
            assert await request(client, mode + '-child-replay', url + '/reaction', guest, child) == resolved

    final = await request(client, mode + '-final', url + '/reaction', host, cast)
    assert not final.get('pending_counterspell')
    effect = final['reaction_effect']
    assert effect['slot_level'] == 2 and effect.get('rebuke_source') == source
    assert effect['slot_used'] == (None if infernal else '2nd')
    assert effect['counterspelled'] is not subtle
    assert effect.get('metamagic') == ('subtle' if subtle else None)
    assert effect.get('sorcery_points_paid', 0) == int(subtle)
    assert effect['damage_dealt'] == (6 if subtle else 0)
    if subtle:
        assert effect['damage_roll']['rolls'] == [3, 4, 5]
        assert (effect['save']['dc'], effect['save']['d20']) == (13 if infernal else 19, 1)
        assert effect['enemy_absorption']['slot_used'] == '1st'
        assert not effect['enemy_absorption']['counterspelled']
    else:
        assert not effect.get('damage_roll') and not effect.get('enemy_absorption')
    assert await request(client, mode + '-exact-final', url + '/reaction', host, cast) == final
    changed = {**cast, 'metamagic': None if subtle else 'subtle'}
    await request(client, mode + '-changed-mode', url + '/reaction', host, changed, status=409)

    await refresh(db_session, session, combat, hero)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == (94 if subtle else 100)
    assert enemy['spell_slots'] == {'1st': int(not subtle), '3rd': int(subtle)}
    assert ('fire_resistance' in (enemy.get('conditions') or [])) is subtle
    assert hero.hp_current == 26 and hero.spell_slots == {'1st': 2, '2nd': int(infernal), '3rd': 1}
    assert hero.class_resources['sorcery_points'] == 7 - int(subtle)
    assert bool(hero.class_resources.get(INFERNAL_REBUKE_USED)) is infernal
    assert get_turn_state(combat, hero.id)['reaction_used'] and get_turn_state(combat, npc['id'])['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    continued = await request(client, mode + '-attack-continue', url + '/ai-turn', host, attack)
    assert continued['next_turn_index'] == 1 and continued.get('reaction_prompt') is None
    if subtle:
        assert continued['attack_result']['d20'] == 12 and continued['damage'] == 4
        assert await request(client, mode + '-attack-exact-replay', url + '/ai-turn', host, attack) == continued
    await refresh(db_session, combat)
    assert not get_turn_state(combat, hero.id)['reaction_used']
    assert rolls == expected_dice and plan.await_count == 1
