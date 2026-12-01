"""Saved identities are references, never permission or a resource refill."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.spell_reference_service import RECORD_KEY, reference_identity
from services.spell_service import SPELL_REGISTRY
from services.third_caster_learning_service import third_caster_spell_access_error
from services.magic_initiate_spell_service import magic_initiate_spell_resource
from services.character_spell_service import build_prepared_spells_update, CharacterSpellError


def sid(name):
    return reference_identity(name)['spell_id']


def hero(**values):
    return SimpleNamespace(char_class='Fighter', subclass='Eldritch Knight', level=7,
        **{'known_spells': [], 'cantrips': [], 'feats': [], 'class_resources': {}, **values})


@pytest.mark.parametrize('saved', ['Shield', '护盾', '5e_2014:spell:shield', '旧守护术'])
def test_saved_identity_authorizes_only_learned_spell_without_mutation(saved):
    actor = hero(known_spells=[saved], class_resources={RECORD_KEY: {
        'version': 1, 'bindings': {'旧守护术': sid('Shield')}}, 'second_wind_used': True})
    before = deepcopy(vars(actor))
    assert third_caster_spell_access_error(actor, '护盾', SPELL_REGISTRY['护盾'], 1) is None
    assert '尚未学习' in third_caster_spell_access_error(actor, '魔法飞弹', SPELL_REGISTRY['魔法飞弹'], 1)
    assert vars(actor) == before


def test_binding_alone_cannot_grant_spell_and_conflict_fails_closed():
    actor = hero(class_resources={RECORD_KEY: {'version': 1, 'bindings': {'旧守护术': sid('Shield')}}})
    assert '尚未学习' in third_caster_spell_access_error(actor, '护盾', SPELL_REGISTRY['护盾'], 1)
    actor.known_spells = ['护盾']
    actor.class_resources[RECORD_KEY]['bindings'] = {'护盾': sid('Sleep')}
    assert '冲突' in third_caster_spell_access_error(actor, '护盾', SPELL_REGISTRY['护盾'], 1)


@pytest.mark.parametrize('remaining', [0, 1])
def test_magic_initiate_old_binding_preserves_use_limit_and_upcast_rule(remaining):
    actor = hero(feats=[{'name': 'Magic Initiate', 'spell': '旧飞弹'}], class_resources={
        RECORD_KEY: {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}},
        'magic_initiate_spell_uses_remaining': remaining})
    before = deepcopy(vars(actor))
    args = {'spell_name': '魔法飞弹', 'spell': SPELL_REGISTRY['魔法飞弹']}
    assert magic_initiate_spell_resource(actor, **args, spell_level=1)['uses_remaining'] == remaining
    assert magic_initiate_spell_resource(actor, **args, spell_level=2) is None
    assert bool(third_caster_spell_access_error(actor, **args, slot_level=1)) == (remaining == 0)
    assert vars(actor) == before


def test_reaction_checks_read_saved_ids_and_aliases_and_do_not_write():
    from services.combat_reaction_service import character_knows_shield, character_knows_counterspell, character_knows_absorb_elements
    from services.feather_fall_service import _character_spell_keys
    actor = hero(known_spells=[sid('Shield'), '旧反制', sid('Absorb Elements'), sid('Feather Fall')],
        class_resources={RECORD_KEY: {'version': 1, 'bindings': {'旧反制': sid('Counterspell')}}})
    before = deepcopy(vars(actor))
    assert character_knows_shield(actor) and character_knows_counterspell(actor) and character_knows_absorb_elements(actor)
    assert 'feather fall' in _character_spell_keys(actor, ('known_spells',))
    assert vars(actor) == before
    actor.class_resources[RECORD_KEY]['bindings'] = {'Shield': sid('Sleep')}
    assert not character_knows_shield(actor) and not character_knows_counterspell(actor)


def test_spell_school_source_keeps_legal_legacy_learning_without_guessing_overfilled_choices():
    spell = SPELL_REGISTRY['易容术']
    actor = hero(known_spells=['Disguise Self'])
    before = deepcopy(vars(actor))
    assert third_caster_spell_access_error(actor, '易容术', spell, 1) is None
    assert vars(actor) == before

    actor.known_spells.append('Sleep')
    assert '无法与当前名额匹配' in third_caster_spell_access_error(actor, '易容术', spell, 1)
    actor.class_resources['third_caster_unrestricted_spells'] = ['Sleep']
    assert '未授权' in third_caster_spell_access_error(actor, '易容术', spell, 1)

    actor.subclass, actor.char_class = 'Arcane Trickster', 'Rogue'
    assert third_caster_spell_access_error(actor, '易容术', spell, 1) is None
    actor.known_spells.append('Healing Word')
    assert '不在法师法术表' in third_caster_spell_access_error(actor, '治愈之语', SPELL_REGISTRY['治愈之语'], 1)


def test_preparation_accepts_identity_but_preserves_old_spellbook_labels():
    args = {'known_spells': ['旧飞弹', 'Shield'], 'level': 3, 'char_class': 'Wizard',
        'derived': {}, 'identity_record': {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}}}
    result = build_prepared_spells_update(**args, requested_spells=[sid('Magic Missile'), '护盾'])
    assert result['prepared_spells'] == ['旧飞弹', 'Shield']
    with pytest.raises(CharacterSpellError, match='重复'):
        build_prepared_spells_update(**args, requested_spells=['Shield', sid('Shield')])
    with pytest.raises(CharacterSpellError, match='known spell list'):
        build_prepared_spells_update(**args, requested_spells=[sid('Sleep')])
    result = build_prepared_spells_update(**{**args, 'char_class': 'Fighter', 'subclass': 'Eldritch Knight'},
        requested_spells=[sid('Shield'), sid('Magic Missile')])
    assert result['prepared_spells'] == args['known_spells']


def test_ai_candidate_pool_can_find_learned_id_and_saved_binding():
    from services.combat_ai_role_decision_service import _best_spell
    actor = {'id': 'mage', 'known_spells': ['旧飞弹'], 'spell_slots': {'1st': 1},
        'class_resources': {RECORD_KEY: {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}}}}
    found = _best_spell(actor, predicate=lambda _name, spell: spell['type'] == 'damage',
        target_id=None, positions={})
    assert found[0] == '魔法飞弹' and found[2] == 1
    actor['known_spells'] = [sid('Magic Missile')]
    assert _best_spell(actor, predicate=lambda *_: True, target_id=None, positions={})[0] == found[0]
