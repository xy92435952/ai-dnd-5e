from copy import deepcopy

import pytest

from models import Character, Session
from services.combat_ai_spell_service import resolve_ai_spell_action
from services.combat_spell_application_service import apply_confirmed_spell_effects
from services.combat_spell_damage_component_service import apply_save_to_damage_components
from services.combat_spell_effect_service import apply_spell_damage_to_target
from services.dnd_rules import calc_derived
from services.spell_service import spell_service
from tests.absorb_elements_helpers import actor_turn, prime_absorb_rider


class Db:
    def __init__(self, *characters): self.characters = {c.id: c for c in characters}
    async def get(self, _model, key): return self.characters.get(key)


def knight():
    scores = dict(str=14, dex=12, con=14, int=16, wis=10, cha=10)
    return Character(id='actor', name='Knight', char_class='Fighter', subclass='Eldritch Knight',
        level=10, ability_scores=scores, derived=calc_derived('Fighter', 10, scores, 'Eldritch Knight'),
        hp_current=30, cantrips=['Shocking Grasp'], spell_slots={'1st': 2},
        class_resources={}, conditions=[], condition_durations={}, equipment={})


@pytest.mark.parametrize('target_kind', ['enemy', 'character'])
@pytest.mark.parametrize('mode', ['normal', 'critical', 'miss', 'off_turn', 'different_type', 'immune'])
async def test_ai_melee_spell_uses_same_rider_and_defenses(combat_server_dice, target_kind, mode):
    caster = knight()
    combat = actor_turn()
    prime_absorb_rider(caster, combat, 'cold' if mode == 'different_type' else 'lightning')
    if mode == 'off_turn': combat.current_turn_index = 1
    defenses = {'resistances': ['lightning'], 'vulnerabilities': ['cold']}
    if mode == 'immune': defenses = {'immunities': ['lightning']}
    target = {'id': 'other', 'name': 'Target', 'hp_current': 100, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10}, **defenses}
    character = Character(id='other', session_id='s', name='Target', char_class='Fighter', level=1, hp_current=100,
        conditions=[], condition_durations={}, class_resources={}, derived={**target['derived'], **defenses})
    enemies = [target] if target_kind == 'enemy' else []
    db = Db(caster, character)
    session = Session(id='s', player_character_id=caster.id, is_multiplayer=False, game_state={'enemies': enemies})
    combat_server_dice(d20=[1 if mode == 'miss' else 20 if mode == 'critical' else 15], damage=[3])
    result = await resolve_ai_spell_action(db, session=session, actor_name=caster.name, is_enemy=target_kind == 'character',
        caster=caster, actor_derived=caster.derived, decided_target_id='other', decided_reason='test',
        decision={'action_type': 'spell', 'action_name': '电击抓握', 'spell_level': 0},
        state=session.game_state, enemies=enemies, enemies_alive=enemies,
        all_characters=[{'id': 'other', 'name': 'Target', 'hp_current': 100, 'derived': character.derived}],
        combat=combat, positions={'actor': {'x': 5, 'y': 5}, 'other': {'x': 6, 'y': 5}}, turn_states={})
    assert result is not None
    expected = {'normal': 4, 'critical': 9, 'miss': 0, 'off_turn': 3, 'different_type': 9, 'immune': 0}[mode]
    assert result.damage == expected
    assert (target['hp_current'] if target_kind == 'enemy' else character.hp_current) == 100 - expected
    assert ('absorb_elements' in caster.class_resources) == (mode in {'miss', 'off_turn'})
    if mode not in {'miss', 'off_turn'}:
        assert result.dice_detail['absorb_elements']['damage'] == (6 if mode == 'critical' else 3)


async def test_readied_spell_on_another_turn_keeps_rider_unspent(combat_server_dice):
    caster = knight()
    combat = actor_turn()
    prime_absorb_rider(caster, combat)
    original = deepcopy(caster.class_resources)
    combat.current_turn_index = 1
    enemies = [{'id': 'other', 'name': 'Target', 'hp_current': 100, 'derived': {'hp_max': 100}}]
    combat_server_dice(damage=[3])
    result = await apply_confirmed_spell_effects(Db(caster), session_id='s', caster_id=caster.id,
        enemies=enemies, target_ids=['other'], is_aoe=False, spell_type='damage', spell_name='电击抓握',
        spell_level=0, spell_mod=3, bonus_healing=False, spell=spell_service.get('电击抓握'),
        damage_values=None, spell_save_dc=15, attack_hit=True, attack_roll={'hit': True},
        combat=combat, resolve_damage=spell_service.resolve_damage, resolve_heal=spell_service.resolve_heal)
    assert result.result_damage == 3 and enemies[0]['hp_current'] == 97
    assert caster.class_resources == original


@pytest.mark.parametrize('target_kind', ['enemy', 'character'])
async def test_same_type_upcast_components_share_save_and_resistance_rounding(target_kind):
    raw = [{'damage': 3, 'damage_type': 'LIGHTNING'}, {'damage': 3, 'damage_type': '闪电'}]
    target = knight()
    target.id, target.hp_current = 'target', 30
    target.derived = {**target.derived, 'resistances': ['lightning']}
    enemy = {'id': 'target', 'name': 'Target', 'hp_current': 30, 'derived': {'hp_max': 30},
        'conditions': ['lightning_resistance']}
    components = apply_save_to_damage_components(raw, save_result={'success': True}, save_ability='dex',
        half_on_save=True, target=target if target_kind == 'character' else enemy)
    assert sum(c['damage'] for c in components) == 3
    result, _ = await apply_spell_damage_to_target(Db(target), 's', [enemy] if target_kind == 'enemy' else [],
        'target', 3, spell_name='Lightning Bolt', spell={'damage_type': 'lightning'}, damage_components=components)
    assert result['damage'] == 1 and result['new_hp'] == 29


async def test_critical_melee_spell_against_dying_character_counts_two_failures(combat_server_dice):
    caster, target = knight(), knight()
    target.id, target.hp_current = 'other', 0
    target.death_saves = {'successes': 0, 'failures': 0, 'stable': False}
    combat = actor_turn()
    prime_absorb_rider(caster, combat, 'lightning')
    combat_server_dice(damage=[1])
    result = await apply_confirmed_spell_effects(Db(caster, target), session_id='s', caster_id=caster.id,
        enemies=[], target_ids=['other'], is_aoe=False, spell_type='damage', spell_name='电击抓握',
        spell_level=0, spell_mod=3, bonus_healing=False, spell=spell_service.get('电击抓握'),
        damage_values=None, spell_save_dc=15, attack_hit=True, is_crit=True,
        attack_roll={'hit': True, 'is_crit': True}, combat=combat,
        resolve_damage=spell_service.resolve_damage, resolve_heal=spell_service.resolve_heal)
    assert result.target_state['death_saves']['failures'] == 2
    assert 'absorb_elements' not in caster.class_resources


async def test_untyped_spell_keeps_base_damage_alongside_upcast_rider():
    from services.combat_spell_hit_rider_service import add_spell_hit_riders
    caster, combat = knight(), actor_turn()
    prime_absorb_rider(caster, combat, 'cold', slot_level=2)
    total, detail, components = add_spell_hit_riders(caster=caster, combat=combat,
        spell_name='Custom melee spell', spell={'type': 'damage', 'range': 1},
        attack_roll={'hit': True}, damage=5, dice_detail={'total': 5}, components=[],
        roll_dice_func=lambda notation: {'rolls': [2, 3], 'total': 5})
    enemy = {'id': 'target', 'name': 'Target', 'hp_current': 30, 'resistances': ['cold']}
    result, _ = await apply_spell_damage_to_target(Db(), 's', [enemy], 'target', total,
        spell_name='Custom melee spell', spell={'type': 'damage', 'range': 1}, damage_components=components)
    assert total == 10 and result['damage'] == 7 and result['new_hp'] == 23
    assert detail['hit_rider_rolls'][0]['notation'] == '2d6'
    assert detail['hit_rider_rolls'][0]['rolls'] == [2, 3]
    assert 'absorb_elements' not in caster.class_resources
