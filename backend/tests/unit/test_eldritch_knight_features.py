from types import SimpleNamespace

import pytest

from services.dnd_rules import calc_derived
from services.eldritch_knight_service import record_war_magic, war_magic_error
from services.combat_turn_state_service import DEFAULT_TURN_STATE, promote_additional_action


def knight(level=10):
    return SimpleNamespace(id='knight', char_class='Fighter', subclass='Eldritch Knight', level=level,
        derived=calc_derived('Fighter', level, dict(str=16, dex=14, con=14, int=16, wis=10, cha=10), 'Eldritch Knight'),
        conditions=[], condition_durations={}, class_resources={})


@pytest.mark.parametrize('off_turn', [False, True])
def test_eldritch_strike_expires_on_source_next_end_and_is_bound_to_one_battle(off_turn):
    from services.eldritch_knight_service import record_eldritch_strike, consume_eldritch_strike, STRIKE_KEY
    from services.combat_condition_duration_service import tick_character_conditions
    source = knight()
    battle = SimpleNamespace(id='battle', turn_order=[{'character_id': 'knight'}, {'character_id': 'other'}], current_turn_index=int(off_turn))
    record_eldritch_strike(source, battle, 'target')
    assert source.condition_durations[STRIKE_KEY]['targets']['target'] == (1 if off_turn else 2)
    other_battle = SimpleNamespace(id='other-battle')
    assert not consume_eldritch_strike(source, other_battle, 'target')
    assert not consume_eldritch_strike(source, battle, 'unmarked')
    if not off_turn:
        tick_character_conditions(source)
        assert source.condition_durations[STRIKE_KEY]['targets']['target'] == 1
    tick_character_conditions(source)
    assert not consume_eldritch_strike(source, battle, 'target')


@pytest.mark.asyncio
async def test_eldritch_strike_affects_only_own_next_save_and_persists_other_targets(monkeypatch):
    from services.eldritch_knight_service import record_eldritch_strike, STRIKE_KEY
    from services.combat_spell_effect_service import roll_spell_save
    from services import dnd_dice
    source, other = knight(), knight()
    other.id = 'other'
    battle = SimpleNamespace(id='battle', turn_order=[{'character_id': 'knight'}], current_turn_index=0)
    record_eldritch_strike(source, battle, 'target')
    record_eldritch_strike(source, battle, 'second')
    class Db:
        async def get(self, _model, entity_id):
            return {'knight': source, 'other': other}.get(entity_id)
    target = {'id': 'target', 'derived': {'saving_throws': {'wis': 0}}}
    dice = iter([18, 18, 3, 18])
    monkeypatch.setattr(dnd_dice, 'roll_dice', lambda _notation: {'rolls': [value := next(dice)], 'total': value})
    args = dict(save_ability='wis', spell_save_dc=15, combat=battle)
    unaffected = await roll_spell_save(Db(), [target], 'target', caster_id='other', **args)
    assert unaffected['success'] and not unaffected['disadvantage']
    assert await roll_spell_save(Db(), [target], 'target', save_ability=None, spell_save_dc=15, caster_id='knight', combat=battle) is None
    affected = await roll_spell_save(Db(), [target], 'target', caster_id='knight', **args)
    assert affected['eldritch_strike'] and affected['disadvantage'] and not affected['success'] and affected['d20'] == 3
    again = await roll_spell_save(Db(), [target], 'target', caster_id='knight', **args)
    assert again['success'] and not again['disadvantage']
    assert source.condition_durations[STRIKE_KEY]['targets'] == {'second': 2}


@pytest.mark.parametrize('confused', [False, True])
def test_repeat_saves_consume_the_same_spell_source_mark(monkeypatch, confused):
    from services.eldritch_knight_service import record_eldritch_strike
    from services.combat_repeat_save_service import resolve_repeat_save_end_of_turn_saves
    from services.combat_confusion_service import resolve_confusion_end_of_turn_save
    from services import dnd_dice
    source = knight()
    battle = SimpleNamespace(id='battle', turn_order=[{'character_id': 'knight'}], current_turn_index=0)
    condition = 'confused' if confused else 'paralyzed'
    target = {'id': 'target', 'conditions': [condition], 'condition_durations': {condition: {
        'duration': 10, 'repeat_save': 'end_of_turn', 'save_ability': 'wis', 'save_dc': 15, 'caster_id': 'knight'}}, 'derived': {}}
    record_eldritch_strike(source, battle, 'target')
    dice = iter([18, 3])
    monkeypatch.setattr(dnd_dice, 'roll_dice', lambda _notation: {'rolls': [value := next(dice)], 'total': value})
    args = dict(combat=battle, spell_sources={'knight': source}, entity_id='target')
    result = resolve_confusion_end_of_turn_save(target, **args) if confused else resolve_repeat_save_end_of_turn_saves(target, **args)[0]
    assert result['save']['eldritch_strike'] and result['save']['disadvantage'] and not result['ended']


@pytest.mark.parametrize('level,cantrip,cost,eligible', [
    (6, True, 'action', False), (7, True, 'action', True), (7, False, 'action', False),
    (17, False, 'action', False), (18, False, 'action', True), (18, True, 'bonus', False),
    (18, False, 'reaction', False)])
def test_war_magic_requires_actual_level_and_action_spell(level, cantrip, cost, eligible):
    scores = dict(str=16, dex=14, con=14, int=16, wis=10, cha=10)
    hero = SimpleNamespace(char_class='Fighter', subclass='Eldritch Knight', level=level,
        derived=calc_derived('Fighter', level, scores, 'Eldritch Knight'), class_resources={})
    turn = dict(DEFAULT_TURN_STATE)
    record_war_magic(hero, turn, is_cantrip=cantrip, action_cost=cost)
    assert bool(turn.get('war_magic_ready')) == eligible
    assert bool(war_magic_error(hero, turn)) != eligible
    if eligible:
        turn.update(action_used=True, additional_actions_remaining=1)
        promote_additional_action(turn)
        assert turn['war_magic_ready'] and not turn['action_used']
        turn['bonus_action_used'] = True
        assert war_magic_error(hero, turn)
        hero.subclass = 'Champion'
        turn['bonus_action_used'] = False
        assert war_magic_error(hero, turn)  # Old cached flag is not an entitlement.
