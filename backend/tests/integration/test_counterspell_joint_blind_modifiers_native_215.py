"""Three real players settle one Counterspell check with blind, individually paid choices."""
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import SessionMember, User
from services import dnd_dice
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.character_control_service import set_character_control
from services.combat_area_cutting_words_service import cutting_words_eligibility
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_bardic_native_receipts_214 import counter_events
from tests.integration.test_counterspell_check_210 import install_target_counter, origin
from tests.integration.test_exploration_trap_absorb_receipts_212 import add_observer
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
BARDIC_CHECK = 'bardic_counterspell_check'
WORDS_CHECK = 'cutting_words_counterspell_check'


def published_roll(value):
    """Pending replies must not disclose any previous participant's adjustment roll."""
    if isinstance(value, dict):
        if value.get('cutting_words_reduction'):
            return True
        for key, item in value.items():
            if key in {'bardic_inspiration', 'cutting_words'} and isinstance(item, dict) and 'roll' in item:
                return True
            if published_roll(item):
                return True
    if isinstance(value, list):
        return any(published_roll(item) for item in value)
    return False


async def test_three_native_operators_each_see_original_check_and_only_largest_cut_applies(
        client, db_session, counter_battle, combat_turn_intent, monkeypatch):
    session, wizard, combat, host, args = counter_battle
    if directory := os.environ.get('C215_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    await install_target_counter(db_session, session)
    wizard.ability_scores = {**wizard.ability_scores, 'int': 16}
    wizard.derived = calc_derived('Wizard', wizard.level, wizard.ability_scores)
    first_lore, first_guest = await add_observer(db_session, session, wizard)
    second_lore = await companion(db_session, session, wizard)
    other = User(id=str(uuid4()), username=f'joint-lore-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(other)
    await db_session.flush()
    second_lore.is_player, second_lore.user_id = True, other.id
    set_character_control(session, second_lore, user_id=other.id)
    db_session.add(SessionMember(session_id=session.id, user_id=other.id, character_id=second_lore.id, role='player',
        last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    multiplayer = deepcopy(session.game_state['multiplayer'])
    multiplayer['online_user_ids'].append(other.id)
    session.game_state = {**session.game_state, 'companion_ids': [first_lore.id, second_lore.id],
                          'multiplayer': multiplayer}
    second_guest = {'Authorization': f'Bearer {create_token(other.id, other.username)}'}
    for index, bard in enumerate((first_lore, second_lore), 1):
        bard.name, bard.char_class, bard.subclass, bard.level = f'Lore {index}', 'Bard', 'Lore', 4
        scores = {'str': 10, 'dex': 12, 'con': 12, 'int': 10, 'wis': 10, 'cha': 16}
        bard.ability_scores, bard.derived = scores, calc_derived('Bard', 4, scores, 'Lore')
        bard.known_spells, bard.prepared_spells, bard.spell_slots, bard.equipment = [], [], {}, {}
        bard.hp_current, bard.conditions = 18, []
        bard.class_resources = {'bardic_inspiration_remaining': 2}
    combat.turn_order = [{'character_id': first_lore.id, 'name': first_lore.name, 'is_player': True},
        *combat.turn_order, {'character_id': second_lore.id, 'name': second_lore.name, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions,
        first_lore.id: {'x': 5, 'y': 6}, second_lore.id: {'x': 4, 'y': 5}}
    await db_session.commit()

    queues = {20: deque([10]), 6: deque([4, 2, 3]), 4: deque([3])}
    rolls = []

    def native_die(low, high):
        assert low == 1 and queues.get(high), ('unexpected server die', low, high, rolls)
        result = queues[high].popleft()
        rolls.append((high, result))
        return result

    monkeypatch.setattr(dnd_dice.random, 'randint', native_die)
    url = f'/game/combat/{session.id}'

    async def http(tag, route, payload=None, *, user=host, status=200):
        return await request(client, f'joint-{tag}', url + route, user, payload, status=status)

    async def snapshot():
        baseline = await saved_state(db_session, session, wizard)
        for model in (first_lore, second_lore, combat):
            await db_session.refresh(model)
        return baseline, deepcopy(combat.turn_states), [deepcopy(bard.class_resources)
            for bard in (first_lore, second_lore)], list(rolls)

    granting = await combat_turn_intent(session.id, {'entity_id': first_lore.id,
        'feature_name': 'bardic_inspiration', 'target_id': wizard.id})
    await http('actual-prior-lore-grant', '/class-feature', granting, user=first_guest)
    ended = await http('actual-prior-lore-end-turn', '/end-turn', await combat_turn_intent(session.id),
                       user=first_guest)
    assert ended['next_turn_index'] == 1
    await snapshot()
    assert not rolls and get_bardic_inspiration_die(wizard) == 'd6'
    assert wizard.class_resources['bardic_inspiration']['source_character_id'] == first_lore.id
    assert [bard.class_resources['bardic_inspiration_remaining'] for bard in (first_lore, second_lore)] == [1, 2]
    assert all(cutting_words_eligibility(bard, wizard, combat) is None for bard in (first_lore, second_lore))
    root = {**args, 'expected_turn_token': turn_token(combat)}
    proposed = await http('actual-spell-roll', '/spell-roll', root)
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    opened = await http('actual-paid-main-spell', '/spell-confirm', confirm)
    assert opened['pending_save'] and rolls == []
    original_view = await http('holder-incoming-counterspell', '')
    actual_counter = original_view['turn_states'][wizard.id]['pending_spell_reaction']
    assert actual_counter['caster_id'] == 'target' and actual_counter['spell_level'] == 4
    paid_counter = choice(wizard, combat, actual_counter, spell_slot_level=3)
    paid = await http('holder-pays-low-counterspell', '/reaction', paid_counter)
    await snapshot()
    assert paid['pending_save'] and rolls == [(20, 10)]
    assert wizard.spell_slots == {'1st': 2, '2nd': 2, '3rd': 1, '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert session.game_state['enemies'][0]['hp_current'] == 100

    operators = ((wizard, host, BARDIC_CHECK), (first_lore, first_guest, WORDS_CHECK),
                 (second_lore, second_guest, WORDS_CHECK))
    prior = [('counter', paid_counter, host)]
    check = {'d20': 10, 'rolls': [10], 'total': 13, 'modifier': 3, 'feature_bonus': 0}
    for index, (actor, credentials, kind) in enumerate(operators):
        current, = windows(session).values()
        assert current.reactor_id == actor.id
        board = await http(f'operator-{index}-board', '', user=credentials)
        active = board['turn_states'][actor.id]['pending_spell_reaction']
        assert active['pending_reaction_id'] == current.reaction_id and active['type'] == active['trigger'] == kind
        assert active['check_roll'] == check and active['reactor_character_id'] == actor.id
        assert not {'success', 'dc', 'outcome'}.intersection(active)
        assert not published_roll(board)
        # The earlier holder prompt targeted the spell it countered. Use its actual
        # native target to prove that subsequent choices were lost on that version.
        assert active['caster_id'] in ({'target', wizard.id} if index == 0 else {wizard.id})
        action = choice(actor, combat, active, kind)
        current_state = await snapshot()
        for rival_index, (_, rival, _) in enumerate(operators):
            if rival_index != index:
                other_view = await http(f'operator-{index}-hidden-from-{rival_index}', '', user=rival)
                assert active['pending_reaction_id'] not in str(other_view) and not published_roll(other_view)
        if index in (1, 2):
            await http(f'operator-{index}-host-cannot-answer', '/reaction', action, status=403)
        assert await snapshot() == current_state
        result = await http(f'operator-{index}-actual-choice', '/reaction', action, user=credentials)
        await snapshot()
        chosen_state = {'result_waiting': result['pending_save'], 'hp': session.game_state['enemies'][0]['hp_current'],
                        'dice': rolls, 'bardic_uses': [bard.class_resources['bardic_inspiration_remaining']
                            for bard in (first_lore, second_lore)]}
        capture(f'joint-{index}-actual-state', chosen_state)
        prior.append((f'operator-{index}', action, credentials))
        assert get_bardic_inspiration_die(wizard) is None
        assert chosen_state['bardic_uses'] == [1 - int(index >= 1), 2 - int(index >= 2)]
        assert bool(get_turn_state(combat, first_lore.id).get('reaction_used')) is (index >= 1)
        assert bool(get_turn_state(combat, second_lore.id).get('reaction_used')) is (index >= 2)
        if index < 2:
            assert result['pending_save'] and chosen_state['hp'] == 100, chosen_state
            assert active['caster_id'] == wizard.id
            assert not counter_events(result, wizard.id) and not published_roll(result)
            state_after_choice = await snapshot()
            waiting = await http(f'root-replay-after-{index}', '/spell-confirm', confirm)
            assert waiting['pending_save'] and not counter_events(waiting, wizard.id) and not published_roll(waiting)
            for tag, original, authentication in prior:
                replay = await http(f'{tag}-replay-after-{index}', '/reaction', original, user=authentication)
                assert replay['pending_save'] and not counter_events(replay, wizard.id) and not published_roll(replay)
            assert await snapshot() == state_after_choice

    terminal = await snapshot()
    assert not result['pending_save'] and not windows(session)
    resolved, = counter_events(result, wizard.id)
    assert (resolved['d20'], resolved['total'], resolved['dc'], resolved['success']) == (10, 14, 14, True)
    assert resolved['bardic_inspiration']['roll'] == 4
    cuts = resolved['cutting_words']
    assert [(item['actor_id'], item['roll'], item['uses_remaining']) for item in cuts] == [
        (first_lore.id, 2, 0), (second_lore.id, 3, 1)]
    assert resolved['cutting_words_reduction'] == 3
    assert rolls == [(20, 10), (6, 4), (6, 2), (6, 3), (4, 3)]
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert result['damage'] == 12 and session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert wizard.spell_slots == {'1st': 2, '2nd': 2, '3rd': 1, '4th': 1}
    for tag, original, authentication in prior:
        owner = original['character_id']
        origin(session, combat, f"reaction:{original['pending_reaction_id']}", owner,
               reaction_command_payload(ReactionRequest(**original)))
        copies = [await http(f'{tag}-terminal-{i}', '/reaction', original, user=authentication) for i in (1, 2)]
        assert copies[0] == copies[1] and counter_events(copies[0], wizard.id) == [resolved]
        assert not copies[0]['pending_save'] and copies[0]['damage'] == 12
    copies = [await http(f'root-terminal-{i}', '/spell-confirm', confirm) for i in (1, 2)]
    assert copies[0] == copies[1] and not copies[0]['pending_save'] and copies[0]['damage'] == 12
    assert counter_events(copies[0], wizard.id) == [resolved]
    assert await snapshot() == terminal
    capture('joint-final', {'result': resolved, 'dice': rolls, 'enemy_hp': 88,
        'roles': [actor.id for actor, _, _ in operators],
        'lore_uses': [bard.class_resources['bardic_inspiration_remaining'] for bard in (first_lore, second_lore)]})
