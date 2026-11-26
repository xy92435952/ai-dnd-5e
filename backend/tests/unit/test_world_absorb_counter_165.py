"""World instant stacks retain one paid parent and the real shared time budget."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from models import Character, Session
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.exploration_counter_context import ExplorationCounterContext, budget, save_budget
from services.world_banishment_return_absorb import _paid_parent, _payment_stamp
from services.world_banishment_absorb_counterspell import root_pending


def original():
    session = Session(id='session', user_id='user', combat_active=False, current_scene='room', game_state={})
    event = {'id': 'event', 'key': 'banishment', 'phase': 'awaiting_choice', 'target_id': 'ward',
        'position': {'x': 2, 'y': 2}, 'trigger_user_id': 'user',
        'hazard': {'damage_type': 'fire', 'rolled_damage': 12}, 'save': {'success': False, 'd20': 1}}
    payment = {'version': 1, 'parent': _paid_parent(event), 'prompt': {'id': 'offer'},
        'request': {'reaction_type': 'absorb_elements', 'spell_slot_level': 3},
        'world_tick': 0, 'target_id': 'ward', 'slot_used': '3rd', 'slot_level': 3,
        'damage_type': 'fire', 'remaining_slots': {'3rd': 0}, 'instant_spell_id': 'instant'}
    payment['stamp'] = _payment_stamp(payment)
    event['absorb_payment'] = payment
    session.game_state = {'_world_banishment_returns': {'version': 1, 'events': {'event': event}, 'requests': {}}}
    context = ExplorationCounterContext(session)
    context.anchor = ['room', 'location', 'material']
    context.entity_positions = {'ward': {'x': 2, 'y': 2, 'z': 0}, 'peer': {'x': 3, 'y': 2, 'z': 0}}
    window = InstantCounterWindow(engine='world_absorb', mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id='ward', pending_spell_id='instant',
        cast_state={'return_event_id': 'event'}, pending_snapshot={'payment_stamp': payment['stamp']},
        stack=[LongCounterFrame(id='root', caster_id='ward', side='party', spell_name='吸收元素', spell_level=3)])
    return session, event, context, window


@pytest.mark.parametrize('mutation', ['save', 'hazard', 'position', 'slot', 'window', 'restamped'])
def test_replaced_paid_return_cannot_become_original_counter_parent(mutation):
    session, event, _, window = original()
    assert root_pending(session, window)['id'] == 'event'
    if mutation == 'save': event['save']['d20'] = 20
    elif mutation == 'hazard': event['hazard']['rolled_damage'] = 6
    elif mutation == 'position': event['position']['x'] = 4
    elif mutation == 'slot': event['absorb_payment']['slot_level'] = 1
    elif mutation == 'window': event['absorb_payment']['instant_spell_id'] = 'different'
    else:
        event['absorb_payment']['slot_level'] = 1
        event['absorb_payment']['stamp'] = _payment_stamp(event['absorb_payment'])
    assert root_pending(session, window) is None


async def test_real_instant_stack_spends_shared_world_budget_without_combat_or_hp(monkeypatch):
    from services import instant_counterspell_service as engine
    from services.long_casting_counterspell_service import _spend
    session, _, context, window = original()
    def actor(identity, slots, spells):
        return Character(id=identity, session_id='session', user_id='user', is_player=True,
            name=identity, char_class='Wizard', level=5, conditions=[], condition_durations={},
            class_resources={}, equipment={}, prepared_spells=spells, known_spells=spells,
            spell_slots=slots, hp_current=100, derived={'hp_max': 100},
            ability_scores={'str':10, 'dex':10, 'con':10, 'int':16, 'wis':10, 'cha':10})
    ward, peer = actor('ward', {'3rd': 0}, ['Absorb Elements']), actor('peer', {'3rd': 1}, ['Counterspell'])
    clock = budget(session)
    clock.used = ['ward']
    save_budget(session, clock)
    context.turn_states['ward'] = {'reaction_used': True}
    async def actors(*args): return {'ward': ward, 'peer': peer}
    monkeypatch.setattr(engine, '_actors', actors)
    await engine.advance(None, session, context, window)
    assert window.reactor_id == 'peer' and not window.outcome
    assert peer.spell_slots == {'3rd': 1} and budget(session).used == ['ward']
    frame = window.stack[-1]
    _spend(session, context, peer, frame, window, slot_level=3)
    frame.answered.append('peer')
    engine.clear_prompt(context, window)
    await engine.advance(None, session, context, window)
    assert window.outcome == 'countered' and peer.spell_slots == {'3rd': 0}
    assert budget(session).used == ['ward', 'peer']
    assert ward.hp_current == peer.hp_current == 100 and session.combat_active is False
    assert not read_long_castings(session)


def read_long_castings(session):
    from services.gameplay_domain import read_gameplay_state
    return read_gameplay_state(session).adjudication.long_castings


def test_old_saved_combat_window_keeps_combat_defaults():
    _, _, _, world = original()
    old = world.model_dump(exclude={'mode', 'exploration_anchor'})
    old['engine'] = 'defense'
    restored = InstantCounterWindow.model_validate(old)
    assert restored.mode == 'combat' and restored.exploration_anchor is None
