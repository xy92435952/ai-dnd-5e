"""2014 all-reaction denial, saved materials and original target deadlines."""
from copy import deepcopy

import pytest

from models import CombatState
from services import combat_shocking_grasp_service as grasp
from services.spell_service import spell_service
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def tick(session, value):
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes, state.world.clock.subminute_rounds = divmod(value, 10)
    write_gameplay_state(session, state)


def target(session):
    return session.game_state['enemies'][0]


@pytest.fixture
def battle(sample_session):
    sample_session.game_state = {**sample_session.game_state, 'enemies': [{
        'id': 'recipient', 'name': 'Recipient', 'hp_current': 50,
        'conditions': [], 'condition_durations': {}, 'class_resources': {}}]}
    combat = CombatState(id='grasp-combat', session_id=sample_session.id,
        round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'original'}, {'character_id': 'recipient'}],
        entity_positions={}, turn_states={})
    return sample_session, combat


async def hit(db, session, combat, caster='original'):
    enemies = deepcopy(session.game_state['enemies'])
    await grasp.apply_shocking_grasp_hit(db, session=session, combat=combat,
        target_id='recipient', enemies=enemies, caster_id=caster,
        spell_name='电击抓握', spell=spell_service.get('电击抓握'))
    session.game_state = {**session.game_state, 'enemies': enemies}
    return deepcopy(grasp.sources(target(session))[-1])


@pytest.mark.parametrize('level,count', [(1, 1), (5, 2), (11, 3), (17, 4)])
def test_grasp_growth_touch_melee_lightning(combat_server_dice, level, count):
    from services.combat_spell_damage_type_service import resolve_spell_damage_type
    from services.combat_spell_roll_service import spell_attack_is_ranged
    spell = spell_service.get('电击抓握')
    assert spell['name_en'] == 'Shocking Grasp' and spell['range'] == 1
    assert not spell_attack_is_ranged(spell)
    assert resolve_spell_damage_type('电击抓握', spell) == 'lightning'
    combat_server_dice(damage=[2])
    damage, dice = spell_service.resolve_damage('电击抓握', 9, 5, character_level=level)
    assert damage == count * 2 and dice['base_roll']['notation'] == f'{count}d8'


@pytest.mark.parametrize('equipment,expected', [
    ({'armor': [{'name': 'Chain Shirt'}]}, True),
    ({'armor': '全身板甲'}, True),
    ({'armor': [{'name': 'Ring Mail'}]}, True),
    ({'armor': [{'name': 'Studded Leather'}]}, False),
    ({'armor': [{'name': 'Hide'}]}, False),
    ({'shield': {'name': 'Shield', 'material': 'steel', 'equipped': True}}, False),
    ({'armor': [{'name': 'Scale Mail', 'material': 'wood'}]}, False),
    ({'armor': [{'name': 'Plate', 'equipped': False}]}, False),
    ({'armor': [{'name': 'Unknown custom', 'type': 'heavy'}]}, False),
    ({'armor': [{'name': 'Custom', 'material': 'steel'}]}, True),
])
def test_only_worn_known_metal_armor_grants_advantage(equipment, expected):
    actor = {'equipment': equipment, 'derived': {'ac': 25}, 'conditions': []}
    before = deepcopy(actor)
    assert grasp.wearing_metal_armor(actor) is expected
    assert actor == before


@pytest.mark.parametrize('form,expected', [('Wolf', False), ('unknown legacy label', True)])
def test_supported_wild_shape_merges_armor_without_guessing_unknown_form(form, expected):
    actor = {'equipment': {'armor': [{'name': 'Plate'}]},
             'class_resources': {'wild_shape_active': form}}
    assert grasp.wearing_metal_armor(actor) is expected


async def test_target_next_start_not_caster_start_or_hit_turn_clears_all_sources(db_session, battle):
    session, combat = battle
    combat.current_turn_index = 1  # A Ready/reaction hit during the recipient's own turn.
    first = await hit(db_session, session, combat)
    second = await hit(db_session, session, combat, 'another-caster')
    saved = deepcopy(grasp.sources(target(session)))
    assert [row['condition_instance_id'] for row in saved] == [first['condition_instance_id'], second['condition_instance_id']]
    await grasp.advance_shocking_grasp_target_start(db_session, session, combat, target_id='recipient')
    assert grasp.sources(target(session)) == saved
    combat.round_number, combat.current_turn_index = 2, 0
    await grasp.advance_shocking_grasp_target_start(db_session, session, combat, target_id='original')
    assert grasp.reactions_blocked(target(session))
    assert len(grasp.sources(target(session))) == 2
    combat.current_turn_index = 1
    await grasp.advance_shocking_grasp_target_start(db_session, session, combat, target_id='recipient')
    assert not grasp.sources(target(session)) and not grasp.reactions_blocked(target(session))


async def test_instantaneous_consequence_blocks_reactions_without_consuming_or_dispelling(
        db_session, battle, sample_character):
    from services.combat_action_rules_service import can_take_reaction, action_blocking_reasons
    from services.dispel_magic_service import apply_dispel_magic, spell_sources
    session, combat = battle
    original = await hit(db_session, session, combat)
    assert not can_take_reaction(target(session)) and not action_blocking_reasons(target(session))
    assert combat.turn_states == {}  # Denial is not a spent reaction.
    assert not spell_sources(target(session))
    def no_roll(*_):
        raise AssertionError('No ongoing spell to dispel')
    await apply_dispel_magic(db_session, caster=sample_character, target=target(session),
        spell_level=3, spell_mod=3, roller=no_roll)
    assert grasp.sources(target(session)) == [original] and target(session)['hp_current'] == 50


@pytest.mark.parametrize('elapsed', [0, 1])
async def test_world_handoff_keeps_original_and_absolute_deadline(db_session, battle, elapsed):
    session, combat = battle
    tick(session, 9)
    original = await hit(db_session, session, combat)
    tick(session, 9 + elapsed)
    await grasp.handoff_shocking_grasp_sources(db_session, session, combat, final_elapsed_rounds=elapsed)
    if elapsed:
        assert not grasp.sources(target(session))
        return
    saved = deepcopy(grasp.sources(target(session))[0])
    assert saved['condition_instance_id'] == original['condition_instance_id']
    assert saved['shocking_grasp_clock']['world_expires_at_tick'] == 10
    assert target(session)['condition_durations']['shocking_grasp']['expires_on'] == 'world_time'
    await db_session.commit()
    await db_session.refresh(session)
    combat.id, combat.current_turn_index = 'new-combat', 1
    await grasp.handoff_shocking_grasp_sources(db_session, session, combat, final_elapsed_rounds=0)
    await grasp.advance_shocking_grasp_target_start(db_session, session, combat, target_id='recipient')
    assert grasp.sources(target(session)) == [saved]  # New initiative does not renew or adopt it.
    tick(session, 10)
    await grasp.advance_world_shocking_grasp(db_session, session, combat=combat)
    assert not grasp.sources(target(session))


def test_unowned_old_label_does_not_invent_blocking_or_private_source():
    actor = {'conditions': ['shocking_grasp'], 'condition_durations': {'shocking_grasp': 1}}
    before = deepcopy(actor)
    assert not grasp.reactions_blocked(actor)
    grasp.project_shocking_grasp(actor)
    assert actor == before


async def test_saved_hit_identity_reentry_does_not_create_another_source(db_session, battle):
    session, combat = battle
    enemies = deepcopy(session.game_state['enemies'])
    kwargs = dict(session=session, combat=combat, target_id='recipient', enemies=enemies,
        caster_id='original', spell_name='电击抓握', spell=spell_service.get('电击抓握'),
        hit_instance_id='original-saved-hit')
    first = await grasp.apply_shocking_grasp_hit(db_session, **kwargs)
    saved = deepcopy(enemies[0])
    assert await grasp.apply_shocking_grasp_hit(db_session, **kwargs) == first
    assert enemies[0] == saved and len(grasp.sources(enemies[0])) == 1
