from unittest.mock import MagicMock

import pytest

from services.combat_enemy_damage_service import apply_enemy_injury


@pytest.mark.parametrize('temporary', [0, 5, 30])
@pytest.mark.parametrize('damage', [0, 7, 25])
async def test_injury_checks_full_damage_even_when_temp_hp_absorbs_everything(combat_server_dice, temporary, damage):
    enemy = {'id': 'e', 'name': 'Caster', 'hp_current': 50, 'derived': {'saving_throws': {'con': 0}},
        'class_resources': {'temporary_hp': temporary}, 'concentration': 'Web', 'conditions': []}
    combat_server_dice(d20=[1])
    db = MagicMock()
    result = await apply_enemy_injury(db, session_id='session', enemy=enemy, damage=damage)
    state = result['target_state']
    assert enemy['hp_current'] == 50 - max(0, damage - temporary)
    assert state['temporary_hp'] == max(0, temporary - damage)
    assert result['damage_result']['damage_to_temporary_hp'] == min(temporary, damage)
    assert enemy['concentration'] == (None if damage else 'Web')
    if damage:
        assert result['concentration_check']['dc'] == max(10, damage // 2)
        assert db.add.call_count == 1
    else:
        assert result['concentration_check'] is None and db.add.call_count == 0


@pytest.mark.parametrize('mode', ['success', 'indomitable', 'legendary', 'both', 'dead', 'incapacitated'])
async def test_enemy_concentration_uses_real_resources_or_breaks_without_a_save(combat_server_dice, mode):
    enemy = {'id': 'e', 'name': 'Caster', 'hp_current': 1 if mode == 'dead' else 50,
        'derived': {'saving_throws': {'con': 0}}, 'concentration': 'Web',
        'conditions': ['stunned'] if mode == 'incapacitated' else [],
        'legendary_resistances': 1 if mode in {'legendary', 'both', 'dead', 'incapacitated'} else 0}
    if mode in {'indomitable', 'both'}:
        enemy.update(char_class='Fighter', level=9, class_resources={'indomitable_remaining': 1})
    combat_server_dice(d20=[20] if mode == 'success' else [1, 20] if mode == 'indomitable' else [1])
    result = await apply_enemy_injury(MagicMock(), enemy=enemy, damage=4)
    check = result['concentration_check']
    assert check['broke'] is (mode in {'dead', 'incapacitated'})
    if mode in {'indomitable', 'both'}:
        assert enemy['class_resources']['indomitable_remaining'] == 0 and check['indomitable']
    if mode in {'legendary', 'both'}:
        assert enemy['legendary_resistances_remaining'] == 0 and check['legendary_resistance_used']
    if mode in {'dead', 'incapacitated'}:
        assert check['automatic'] and 'd20' not in check and not check.get('legendary_resistance_used')


@pytest.mark.parametrize('mode', ['bless', 'indomitable', 'legendary'])
async def test_ai_area_saves_are_frozen_before_concentration_cleanup_and_use_actual_enemies(db_session,
        sample_session, combat_server_dice, mode):
    from copy import deepcopy
    from services.combat_ai_spell_damage_service import apply_ai_damage_spell
    from services.combat_ai_spell_models import AiSpellResolution
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_service import CombatService
    enemies = [{'id': name, 'name': name, 'hp_current': 40, 'derived': {'hp_max': 40, 'saving_throws': {'dex': 0, 'con': 0}},
        'class_resources': {'temporary_hp': 30}, 'concentration': 'Bless' if name == 'caster' else None,
        'conditions': ['blessed'], 'condition_durations': {'blessed': 10}} for name in ('caster', 'guard')]
    if mode == 'indomitable':
        enemies[1].update(char_class='Fighter', level=9)
        enemies[1]['class_resources']['indomitable_remaining'] = 1
    if mode == 'legendary':
        enemies[1]['legendary_resistances'] = 1
    for enemy in enemies:
        track_concentration_condition(enemy, 'blessed', caster_id='caster', spell_name='Bless', condition_preexisting=False)
    sample_session.game_state = {**sample_session.game_state, 'enemies': deepcopy(enemies)}
    spell = MagicMock()
    spell.resolve_damage.return_value = (12, {'total': 12})
    resolution = AiSpellResolution('Burning Hands', 1, 'caster', {'aoe': True, 'save': 'dex', 'half_on_save': True, 'damage_type': 'fire'}, False)
    combat_server_dice(d20=[1, 8, 1] if mode == 'bless' else [1, 1, 20, 1] if mode == 'indomitable' else [1, 1, 1], damage=[3])
    await apply_ai_damage_spell(db_session, resolution=resolution, session=sample_session, enemies=enemies,
        enemies_alive=deepcopy(enemies), all_characters=[], is_enemy=False, spell_mod=0, spell_save_dc=10,
        state=deepcopy(sample_session.game_state), spell_service_obj=spell, combat_service=CombatService())
    assert [row['damage'] for row in resolution.aoe_results] == [12, 6]
    assert [row['temporary_hp'] for row in resolution.aoe_results] == [18, 24]
    assert [row['hp_after'] for row in resolution.aoe_results] == [40, 40]
    assert all(enemy['hp_current'] == 40 and 'blessed' not in enemy['conditions'] for enemy in enemies)
    assert enemies[0]['concentration'] is None
    if mode == 'indomitable':
        assert enemies[1]['class_resources']['indomitable_remaining'] == 0
        assert resolution.aoe_results[1]['class_resources']['indomitable_remaining'] == 0
    if mode == 'legendary':
        assert enemies[1]['legendary_resistances_remaining'] == 0
    await db_session.commit()
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'] == enemies
