from copy import deepcopy

import pytest
from fastapi import HTTPException

from models import Character, CombatState
from services.combat_spell_save_phase_service import advance_spell_save_phase, accept_spell_save_choice
from services.combat_spell_application_service import apply_confirmed_spell_effects
from services.combat_spell_effect_service import roll_spell_save
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.indomitable_service import PENDING_INDOMITABLE, reroll_failed_save


async def test_spell_phase_waits_for_each_human_and_applies_saved_results_without_more_dice(db_session,
        sample_session, sample_character, combat_server_dice, monkeypatch):
    hero, session = sample_character, sample_session
    hero.level, hero.char_class, hero.hp_current = 9, 'Fighter', 50
    hero.conditions, hero.condition_durations = [], {}
    hero.class_resources = {'indomitable_remaining': 1, 'bardic_inspiration': {
        'die': 'd8', 'uses_remaining': 1, 'source_character_id': 'bard'}}
    other = Character(id='second-defender', session_id=session.id, user_id=hero.user_id, is_player=True,
        name='Second', char_class='Fighter', race='Human', level=9, hp_current=50,
        conditions=[], condition_durations={}, ability_scores=hero.ability_scores, derived=hero.derived,
        class_resources={'indomitable_remaining': 1})
    db_session.add(other)
    await db_session.flush()
    enemy = {'id': 'enemy', 'name': 'Enemy Fighter', 'char_class': 'Fighter', 'level': 9, 'hp_current': 50,
        'derived': {'hp_max': 50, 'saving_throws': {'wis': 0}}, 'class_resources': {'indomitable_remaining': 1}}
    combat = CombatState(id='battle', session_id=session.id, current_turn_index=0, round_number=1,
        turn_order=[{'character_id': hero.id}], turn_states={})
    spell = {'name_en': 'Fireball', 'type': 'damage', 'save': 'wis', 'half_on_save': True}
    options = dict(session=session, combat=combat, caster_id=None, spell_name='Fireball', spell=spell,
        target_ids=[hero.id, other.id, 'enemy'], spell_save_dc=15,
        origin={'source': 'confirmed', 'pending_spell_id': 'spell'}, enemies=[enemy],
        use_bardic_inspiration=True, bardic_inspiration_roll=2, bardic_target_id=hero.id)
    combat_server_dice(d20=[2, 20, 3, 2, 20])
    phase, first = await advance_spell_save_phase(db_session, **options)
    assert first['reactor_character_id'] == hero.id
    assert phase['remaining'] == [other.id, 'enemy']
    assert [hero.hp_current, other.hp_current, enemy['hp_current']] == [50, 50, 50]
    assert hero.class_resources['bardic_inspiration']['uses_remaining'] == 0
    chosen = reroll_failed_save(hero, first['save_result'])
    phase = accept_spell_save_choice(first['continuation'], chosen)
    state = get_turn_state(combat, hero.id)
    state.pop(PENDING_INDOMITABLE)
    save_turn_state(combat, hero.id, state)
    phase, second = await advance_spell_save_phase(db_session, **options, phase=phase)
    assert second['reactor_character_id'] == other.id
    assert phase['results'][hero.id]['d20'] == 20
    assert [hero.hp_current, other.hp_current, enemy['hp_current']] == [50, 50, 50]
    phase = accept_spell_save_choice(second['continuation'], second['save_result'])
    state = get_turn_state(combat, other.id)
    state.pop(PENDING_INDOMITABLE)
    save_turn_state(combat, other.id, state)
    phase, prompt = await advance_spell_save_phase(db_session, **options, phase=phase)
    assert prompt is None and phase['remaining'] == []
    assert [phase['results'][key]['d20'] for key in options['target_ids']] == [20, 3, 20]
    assert hero.class_resources['indomitable_remaining'] == 0
    assert other.class_resources['indomitable_remaining'] == 1
    assert enemy['class_resources']['indomitable_remaining'] == 0
    def forbidden_roll(*_):
        raise AssertionError('completed spell saves cannot roll again')
    monkeypatch.setattr('services.combat_spell_effect_service.roll_saving_throw', forbidden_roll)
    result = await apply_confirmed_spell_effects(db_session, session=session, session_id=session.id,
        enemies=[enemy], target_ids=options['target_ids'], is_aoe=True, spell_type='damage',
        spell_name='Fireball', spell_level=3, spell_mod=0, bonus_healing=False, spell=spell,
        damage_values=None, spell_save_dc=15, use_bardic_inspiration=True,
        bardic_target_id=hero.id, resolved_saves=phase['results'],
        resolve_damage=lambda *_: (20, {'total': 20}), resolve_heal=lambda *_: (0, {}))
    assert [r['damage'] for r in result.aoe_results] == [10, 20, 10]
    assert hero.class_resources['bardic_inspiration']['uses_remaining'] == 0


async def test_spell_phase_rejects_changed_context_before_continuing(db_session, sample_session, sample_character):
    from types import SimpleNamespace
    combat = SimpleNamespace(id='battle', current_turn_index=0, round_number=1,
        turn_order=[{'character_id': sample_character.id}], turn_states={})
    options = dict(session=sample_session, combat=combat, caster_id=None, spell_name='Fireball',
        spell={'type': 'damage', 'save': 'dex'}, target_ids=[sample_character.id], spell_save_dc=15,
        origin={'source': 'confirmed', 'pending_spell_id': 'spell'})
    phase = {'signature': {}, 'remaining': [sample_character.id], 'results': {}, 'bardic_spent': False}
    unchanged = deepcopy(phase)
    with pytest.raises(HTTPException) as exc:
        await advance_spell_save_phase(db_session, **options, phase=phase)
    assert exc.value.status_code == 409 and phase == unchanged
    with pytest.raises(HTTPException) as exc:
        await roll_spell_save(db_session, [], sample_character.id, save_ability='dex',
            spell_save_dc=15, resolved_saves={})
    assert exc.value.status_code == 409
