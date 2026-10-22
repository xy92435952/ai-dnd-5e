from types import SimpleNamespace

import pytest

from services.cantrip_scaling_service import spell_damage_level
from services.spell_service import spell_service


@pytest.mark.parametrize('level,count', [(1, 1), (4, 1), (5, 2), (10, 2), (11, 3), (16, 3), (17, 4), (20, 4)])
@pytest.mark.parametrize('name,faces', [('电击抓握', 8), ('火焰射线', 10), ('毒液喷射', 12)])
def test_cantrip_growth_uses_character_level_not_slot_or_modifier(combat_server_dice, level, count, name, faces):
    combat_server_dice(damage=[2])
    amount, detail = spell_service.resolve_damage(name, 9, 5, character_level=level)
    assert amount == count * 2
    assert detail['base_roll']['notation'] == f'{count}d{faces}'
    assert detail['base_roll']['rolls'] == [2] * count and detail['extra_rolls'] == []
    assert spell_service.calc_upcast_dice(name, 0, character_level=level) == f'{count}d{faces}'


def test_character_level_does_not_increase_leveled_spell_or_merge_eldritch_beams(combat_server_dice):
    combat_server_dice(damage=[2])
    low = spell_service.resolve_damage('灼热之手', 2, character_level=1)
    high = spell_service.resolve_damage('灼热之手', 2, character_level=20)
    assert high == low and high[0] == 8
    blast = spell_service.get('精神爆炸')
    assert blast['beam_count_scale']['17'] == 4 and 'cantrip_scale' not in blast
    assert spell_service.resolve_damage('精神爆炸', 0, character_level=20)[1]['base_roll']['notation'] == '1d10'


@pytest.mark.parametrize('caster,expected', [
    (SimpleNamespace(level=17, derived={'caster_level': 5}), 17),
    ({'level': 11, 'cr': 2}, 11), ({'spellcaster_level': 18, 'level': 2}, 18),
    ({'cr': 20, 'derived': {'proficiency_bonus': 6}}, 1),
])
def test_damage_level_never_uses_spell_slots_proficiency_or_challenge(caster, expected):
    assert spell_damage_level(caster) == expected


@pytest.mark.parametrize('level,count', [(5, 2), (11, 3), (17, 4)])
@pytest.mark.parametrize('critical', [False, True])
async def test_ai_character_cantrip_rolls_scaled_dice_before_critical(combat_server_dice, level, count, critical):
    from models import Session
    from services.combat_ai_spell_service import resolve_ai_spell_action
    from tests.unit.test_absorb_spell_hit_service import knight, Db
    from tests.absorb_elements_helpers import actor_turn
    caster = knight()
    caster.level = level
    combat = actor_turn()
    enemy = {'id': 'other', 'name': 'Target', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}}
    session = Session(id='s', player_character_id=caster.id, is_multiplayer=False, game_state={'enemies': [enemy]})
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    result = await resolve_ai_spell_action(Db(caster), session=session, actor_name=caster.name,
        is_enemy=False, caster=caster, actor_derived=caster.derived, decided_target_id='other',
        decided_reason='test', decision={'action_type': 'spell', 'action_name': '电击抓握'},
        state=session.game_state, enemies=[enemy], enemies_alive=[enemy], all_characters=[],
        combat=combat, positions={'actor': {'x': 5, 'y': 5}, 'other': {'x': 6, 'y': 5}}, turn_states={})
    assert result.damage == count * 3 * (2 if critical else 1)
    assert result.dice_detail['base_roll']['rolls'] == [3] * count
    if critical: assert result.dice_detail['crit_rolls'][0]['rolls'] == [3] * count
    assert result.dice_detail['character_level'] == level
