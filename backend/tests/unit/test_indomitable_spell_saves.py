from types import SimpleNamespace

import pytest

from services.character_control_service import set_character_control
from services.combat_ai_spell_damage_service import apply_ai_damage_spell
from services.combat_ai_spell_models import AiSpellResolution
from services.combat_spell_application_service import apply_confirmed_spell_effects
from services.combat_spell_effect_service import roll_spell_save
from services.combat_service import CombatService


def prepare_defender(session, hero, kind):
    hero.level, hero.char_class, hero.hp_current = 9, 'Fighter', 50
    hero.class_resources = {'indomitable_remaining': 1}
    hero.conditions, hero.condition_durations = [], {}
    if kind == 'ai_character':
        set_character_control(session, hero, user_id=None)
    enemy = {'id': 'defender', 'name': 'Knight', 'char_class': 'Fighter', 'level': 9,
        'hp_current': 50, 'conditions': [], 'condition_durations': {},
        'class_resources': {'indomitable_remaining': 1}, 'derived': {'hp_max': 50, 'saving_throws': {'wis': 0}}}
    return enemy if kind == 'enemy' else hero


@pytest.mark.parametrize('kind', ['enemy', 'ai_character', 'human_character'])
@pytest.mark.parametrize('aoe', [False, True])
@pytest.mark.parametrize('spell_type', ['damage', 'control'])
async def test_common_spell_path_auto_rerolls_only_ai_defender(db_session, sample_session,
        sample_character, combat_server_dice, kind, aoe, spell_type):
    session, hero = sample_session, sample_character
    actor = prepare_defender(session, hero, kind)
    enemies = [actor] if kind == 'enemy' else []
    target_id = actor['id'] if kind == 'enemy' else hero.id
    combat_server_dice(d20=[2, 20])
    result = await apply_confirmed_spell_effects(db_session, session_id=session.id, session=session,
        enemies=enemies, target_ids=[target_id], is_aoe=aoe, spell_type=spell_type,
        spell_name='Hold Person' if spell_type == 'control' else 'Fireball', spell_level=3,
        spell_mod=0, bonus_healing=False, spell={'type': spell_type, 'save': 'wis', 'half_on_save': True},
        damage_values=None, spell_save_dc=15,
        resolve_damage=lambda *_, **__: (20, {'total': 20}), resolve_heal=lambda *_: (0, {}))
    actual = actor if kind == 'enemy' else hero.__dict__
    assert actual['class_resources']['indomitable_remaining'] == (1 if kind == 'human_character' else 0)
    if spell_type == 'damage':
        assert actual['hp_current'] == (30 if kind == 'human_character' else 40)
        target_result = result.aoe_results[0] if aoe else result.target_state
        save = target_result['save']
    else:
        assert ('paralyzed' in actual['conditions']) == (kind == 'human_character')
        save = result.save_detail
    assert save['d20'] == (2 if kind == 'human_character' else 20)
    if kind != 'human_character':
        assert save['indomitable']['original_d20'] == 2
    if kind == 'enemy':
        assert result.enemies_changed


@pytest.mark.parametrize('kind', ['enemy', 'ai_character', 'human_character'])
@pytest.mark.parametrize('aoe', [False, True])
async def test_ai_damage_path_keeps_actual_resource_and_save_results(db_session, sample_session,
        sample_character, combat_server_dice, kind, aoe):
    session, hero = sample_session, sample_character
    actor = prepare_defender(session, hero, kind)
    enemies = [actor] if kind == 'enemy' else []
    target_id = actor['id'] if kind == 'enemy' else hero.id
    resolution = AiSpellResolution(spell_name='Fireball', spell_level=3, spell_target=target_id,
        spell_data={'save': 'wis', 'half_on_save': True, 'aoe': aoe}, is_cantrip=False)
    combat_server_dice(d20=[2, 20])
    await apply_ai_damage_spell(db_session, resolution=resolution, session=session, enemies=enemies,
        enemies_alive=enemies, all_characters=[{'id': hero.id, 'hp_current': 50,
            'derived': {'saving_throws': {'wis': 0}}}], is_enemy=kind != 'enemy', spell_mod=0,
        spell_save_dc=15, state=session.game_state or {}, combat_service=CombatService(),
        spell_service_obj=SimpleNamespace(resolve_damage=lambda *_, **__: (20, {'total': 20})))
    actual = actor if kind == 'enemy' else hero.__dict__
    assert actual['hp_current'] == (30 if kind == 'human_character' else 40)
    assert actual['class_resources']['indomitable_remaining'] == (1 if kind == 'human_character' else 0)
    target_result = resolution.aoe_results[0] if aoe else resolution.target_state
    assert target_result['save']['d20'] == (2 if kind == 'human_character' else 20)
    if kind != 'human_character':
        assert target_result['class_resources']['indomitable_remaining'] == 0
        assert target_result['save']['indomitable']['original_d20'] == 2


@pytest.mark.parametrize('reroll', [2, 20])
async def test_enemy_can_use_legendary_resistance_only_if_indomitable_also_fails(db_session, combat_server_dice, reroll):
    enemy = {'id': 'knight', 'char_class': 'Fighter', 'level': 9, 'class_resources': {'indomitable_remaining': 1},
        'legendary_resistances': 1, 'derived': {'saving_throws': {'wis': 0}}}
    combat_server_dice(d20=[2, reroll])
    save = await roll_spell_save(db_session, [enemy], 'knight', save_ability='wis', spell_save_dc=15)
    assert save['success'] and save['indomitable']['original_d20'] == 2
    assert enemy['class_resources']['indomitable_remaining'] == 0
    assert enemy.get('legendary_resistances_remaining', 1) == (0 if reroll == 2 else 1)


async def test_ai_does_not_spend_indomitable_against_an_immune_control_effect(db_session, combat_server_dice):
    from services.combat_spell_effect_service import apply_control_spell_to_target
    enemy = {'id': 'knight', 'char_class': 'Fighter', 'level': 9, 'class_resources': {'indomitable_remaining': 1},
        'condition_immunities': ['paralyzed'], 'derived': {'saving_throws': {'wis': 0}}, 'conditions': []}
    combat_server_dice(d20=[2, 20])
    result = await apply_control_spell_to_target(db_session, [enemy], 'knight', session_id='session',
        condition_name='paralyzed', save_ability='wis', spell_save_dc=15)
    assert result['immune'] and not result['applied']
    assert enemy['class_resources']['indomitable_remaining'] == 1
