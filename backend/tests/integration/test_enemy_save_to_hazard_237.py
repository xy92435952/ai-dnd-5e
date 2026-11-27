"""A native AI saving throw remains the paid action as the next enemy defends."""
import pytest

from services.ai_counterspell_service import identity
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_c208_ai_acid_splash import acid_battle, arrange, spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_ai_paid_acid_save_then_enemy_turn_start_counter(client, db_session, acid_battle, recorded_dice, monkeypatch):
    session, hero, _, combat, host, caster, _, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy', target_count=1)
    hero.char_class, hero.subclass, hero.level = 'Fighter', None, 9
    hero.derived = {**calc_derived('Fighter', 9, hero.ability_scores), 'hp_max': 100}
    hero.class_resources, hero.proficient_saves = {'indomitable_remaining': 1}, ['str', 'con']
    enemy = {'id': 'hazard-mage', 'name': 'Hazard mage', 'hp_current': 100,
        'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Absorb Elements'],
        'prepared_spells': ['Absorb Elements'], 'spell_slots': {'1st': 1}, 'ability_scores': {'dex': 10},
        'derived': {'hp_max': 100, 'ac': 10}, 'conditions': [], 'condition_durations': {}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.turn_order = [combat.turn_order[0], {'character_id': enemy['id'], 'is_enemy': True}, *combat.turn_order[1:]]
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 14, 'y': 5}}
    combat.grid_data = {**combat.grid_data, '14_5': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=15)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1, 1], damage=[2, 3, 5])
    url = f'/game/combat/{session.id}'
    token = turn_token(combat)
    command = {'combat_id': str(combat.id), 'expected_turn_token': token}
    root_key = identity(str(combat.id), token)
    opening = await request(client, 'acid-save-open', url + '/ai-turn', host, command)
    assert opening['pending_save'] and not opening.get('pending_counterspell'), opening
    await db_session.refresh(session)
    assert combat_receipt(session, root_key) is None
    board = await request(client, 'acid-save-board', url, host)
    paid_save = {'character_id': hero.id, 'combat_id': str(combat.id), 'reaction_type': 'decline',
        'pending_reaction_id': board['turn_states'][hero.id]['pending_indomitable']['pending_reaction_id']}
    waiting = await request(client, 'acid-save-completed', url + '/reaction', host, paid_save)
    assert waiting['pending_counterspell'] and waiting['turn_start_hazard']['target_id'] == enemy['id']
    await db_session.refresh(session)
    parent = combat_receipt(session, root_key)
    assert parent and parent.actor_character_id == caster
    assert parent.response['reaction_prompt']['hazard_target_id'] == enemy['id']
    prompt = await guest_prompt(client, 'acid-next-enemy-board', url, guest, observer, enemy['id'])
    counter = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    resolved = await request(client, 'acid-next-enemy-counter', url + '/reaction', guest, counter)
    assert resolved['turn_start_hazard']['hp_after'] == 95
    final = await request(client, 'acid-next-enemy-replay', url + '/ai-turn', host, command)
    assert final['turn_start_hazard']['hp_after'] == 95
    assert decision.await_count == 1 and rolls.count((20, 1)) == 2 and rolls.count((6, 5)) == 1
