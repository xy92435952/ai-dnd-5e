"""Damage, incapacity and Ready release close one saved concentration identity."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.concentration_identity_service import (
    INSTANCE_KEY, bind_concentration_check, saved_concentration_replaced, public_class_resources,
)
from services.combat_concentration_service import break_concentration_if_incapacitated, finish_concentration_check
from services.combat_ready_spell_concentration_service import clear_ready_spell_concentration_hold


def actor(name='Web'):
    return SimpleNamespace(id='caster', name='Caster', concentration=name, hp_current=30,
        death_saves=None, conditions=[], class_resources={'indomitable_remaining': 2})


@pytest.mark.parametrize('reason', ['failed_save', 'incapacitated', 'stunned', 'paralyzed', 'unconscious', 'dead'])
@pytest.mark.parametrize('legacy', [False, True])
def test_damage_and_incapacity_record_an_end_once(reason, legacy):
    caster = actor()
    check = {'spell_name': 'Web', 'dc': 10, 'broke': True,
        'roll_result': {'d20': 1, 'modifier': 0, 'total': 1, 'success': False}}
    if not legacy: bind_concentration_check(caster, check)
    if reason == 'failed_save':
        result = finish_concentration_check(caster, check, 'session')
    else:
        caster.conditions = [reason]
        if reason == 'dead':
            caster.hp_current = 0
            caster.death_saves = {'successes': 0, 'failures': 3}
        result = break_concentration_if_incapacitated(caster, 'session')
    assert result.dice_result['broke'] and caster.concentration is None
    assert saved_concentration_replaced(caster, check)
    ended = deepcopy(caster.class_resources)
    assert ended[INSTANCE_KEY]['spell_name'] is None
    assert break_concentration_if_incapacitated(caster, 'session') is None
    assert caster.class_resources == ended
    assert public_class_resources(caster) == {'indomitable_remaining': 2}
    if not legacy:
        retry = finish_concentration_check(caster, check, 'session')
        assert retry.dice_result['cancelled'] and not retry.dice_result['broke']
        assert caster.class_resources == ended


def test_ready_energy_release_ends_identity_and_cannot_end_a_different_hold():
    caster = actor('准备法术: Magic Missile')
    check = {}
    bind_concentration_check(caster, check)
    ready = {'spell_name': 'Magic Missile', 'concentration_spell_name': caster.concentration}
    assert clear_ready_spell_concentration_hold(caster, ready)['concentration'] is None
    assert saved_concentration_replaced(caster, check)
    ended = deepcopy(caster.class_resources)
    assert clear_ready_spell_concentration_hold(caster, ready) is None
    assert caster.class_resources == ended
    caster.concentration = '准备法术: Fire Bolt'
    assert clear_ready_spell_concentration_hold(caster, ready) is None
    assert caster.concentration == '准备法术: Fire Bolt'


async def test_ended_pin_still_cleans_effect_after_catalog_label_is_gone():
    from services.combat_concentration_effect_service import track_concentration_condition, clear_concentration_effects_for_caster
    from services.spell_reference_service import reference_identity
    caster = actor('Archived web label')
    pin = {'version': 1, 'spell_id': reference_identity('Web')['spell_id']}
    caster.class_resources[INSTANCE_KEY] = {'id': 'original', 'spell_name': caster.concentration,
        'spell_identity': pin, 'legacy': False}
    victim = {'id': 'target', 'name': 'Target', 'conditions': ['restrained']}
    track_concentration_condition(victim, 'restrained', caster_id=caster.id,
        spell_name='Web', spell_identity=pin, condition_preexisting=False)
    session = SimpleNamespace(game_state={'enemies': [victim]})
    check = {'spell_name': caster.concentration}
    bind_concentration_check(caster, check)
    caster.conditions = ['stunned']
    ended = break_concentration_if_incapacitated(caster, 'session')
    assert saved_concentration_replaced(caster, check)
    updates = await clear_concentration_effects_for_caster(None, session, caster.id,
        spell_name=ended.dice_result['spell_name'], characters=[caster])
    assert updates[0]['removed_conditions'] == ['restrained']
    assert session.game_state['enemies'][0]['conditions'] == []
    from services.spell_effect_identity_service import concentration_metadata
    assert concentration_metadata(caster, 'Archived web label')['spell_identity'] == pin
    # An unrelated explicit cleanup cannot borrow the previous spell's pin.
    assert 'spell_identity' not in concentration_metadata(caster, 'Bless')


@pytest.mark.parametrize('reason', ['failed_save', 'incapacitated', 'dead'])
async def test_enemy_exit_persists_pin_and_cleans_original_source(db_session, sample_session, combat_server_dice, reason):
    from services.combat_enemy_damage_service import apply_enemy_injury
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.spell_reference_service import reference_identity
    pin = {'version': 1, 'spell_id': reference_identity('Web')['spell_id']}
    caster = {'id': 'enemy-caster', 'name': 'Caster', 'hp_current': 1 if reason == 'dead' else 30,
        'derived': {'saving_throws': {'con': 0}}, 'concentration': 'Archived web label',
        'conditions': ['stunned'] if reason == 'incapacitated' else [],
        'class_resources': {INSTANCE_KEY: {'id': 'old-cast', 'spell_name': 'Archived web label',
            'spell_identity': pin, 'legacy': False}}}
    victim = {'id': 'target', 'name': 'Target', 'hp_current': 30, 'conditions': ['restrained']}
    track_concentration_condition(victim, 'restrained', caster_id=caster['id'],
        spell_name='Web', spell_identity=pin, condition_preexisting=False)
    enemies = [caster, victim]
    sample_session.game_state = {**sample_session.game_state, 'enemies': deepcopy(enemies)}
    check = {}
    bind_concentration_check(caster, check)
    combat_server_dice(d20=[1])
    result = await apply_enemy_injury(db_session, session=sample_session, enemy=caster, enemies=enemies, damage=4)
    assert result['concentration_check']['broke'] and saved_concentration_replaced(caster, check)
    assert victim['conditions'] == [] and caster['hp_current'] == (0 if reason == 'dead' else 26)
    assert INSTANCE_KEY not in str(result)
    await db_session.commit()
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'] == enemies
    assert sample_session.game_state['enemies'][0]['class_resources'][INSTANCE_KEY]['ended_spell']['spell_identity'] == pin


async def test_control_spell_preserves_the_working_enemy_list_while_ending_its_cast(db_session, sample_session):
    from services.combat_spell_effect_service import apply_control_spell_to_target
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.spell_reference_service import reference_identity
    pin = {'version': 1, 'spell_id': reference_identity('Web')['spell_id']}
    caster = {'id': 'enemy-caster', 'name': 'Caster', 'hp_current': 30,
        'concentration': 'Archived web label', 'conditions': [],
        'class_resources': {INSTANCE_KEY: {'id': 'old-cast', 'spell_name': 'Archived web label',
            'spell_identity': pin, 'legacy': False}}}
    victim = {'id': 'target', 'name': 'Target', 'hp_current': 30, 'conditions': ['restrained']}
    track_concentration_condition(victim, 'restrained', caster_id=caster['id'],
        spell_name='Web', spell_identity=pin, condition_preexisting=False)
    enemies = [caster, victim]
    sample_session.game_state = {**sample_session.game_state, 'enemies': deepcopy(enemies)}
    result = await apply_control_spell_to_target(db_session, enemies, caster['id'],
        session_id=sample_session.id, session=sample_session, condition_name='stunned',
        save_ability=None, spell_save_dc=15)
    assert result['applied'] and caster['concentration'] is None
    assert victim['conditions'] == []
    assert 'stunned' in caster['conditions']
    # The normal caller persists its working list after effect resolution.
    sample_session.game_state = {**sample_session.game_state, 'enemies': enemies}
    await db_session.commit()
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'] == enemies
