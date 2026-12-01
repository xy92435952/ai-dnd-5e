from copy import deepcopy

from fastapi import HTTPException
import pytest

from services.combat_spell_reference_service import execution_identity_fields, saved_spell_name
from services.spell_service import SPELL_REGISTRY

SID = '5e_2014:spell:magic-missile'


@pytest.fixture
def renamed(monkeypatch):
    spell = deepcopy(SPELL_REGISTRY['魔法飞弹'])
    monkeypatch.delitem(SPELL_REGISTRY, '魔法飞弹')
    monkeypatch.setitem(SPELL_REGISTRY, '新译飞弹', spell)
    return spell


@pytest.mark.parametrize('name', ['魔法飞弹', 'Magic Missile', SID])
def test_legacy_execution_resolves_frozen_identity_without_rewriting_names(renamed, name):
    saved = {'spell_name': name, 'original_payload': {'spell_name': name}, 'concentration_spell_name': 'ready:' + name}
    before = deepcopy(saved)
    assert saved_spell_name(saved) == '新译飞弹'
    assert saved == before


def test_new_names_are_pinned_from_the_current_catalog_and_arbitrary_legacy_names_need_evidence(renamed):
    assert execution_identity_fields('新译飞弹') == {'spell_identity': {'version': 1, 'spell_id': SID}}
    assert saved_spell_name({'spell_name': '未登记飞弹'}) == '未登记飞弹'
    assert saved_spell_name({'spell_name': '未登记飞弹'}, snapshot=renamed) == '新译飞弹'
    saved = {'spell_name': '未登记飞弹', **execution_identity_fields('新译飞弹')}
    assert saved_spell_name(saved) == '新译飞弹'


@pytest.mark.parametrize('saved,snapshot', [
    ({'spell_name': 'Shield', 'spell_identity': {'version': 1, 'spell_id': SID}}, None),
    ({'spell_name': '魔法飞弹', 'spell_identity': {'version': 2, 'spell_id': SID}}, None),
    ({'spell_name': '魔法飞弹', 'spell_identity': {'version': 1, 'spell_id': 'unknown'}}, None),
    ({'spell_name': '魔法飞弹'}, {'name_en': 'Shield'}),
    ({'spell_name': '魔法飞弹'}, {'name_en': 'Magic Missile', 'rules_version': '5e_2024'}),
])
def test_execution_conflicts_are_rejected_without_mutation(renamed, saved, snapshot):
    before = deepcopy(saved)
    with pytest.raises(HTTPException) as error:
        saved_spell_name(saved, snapshot=snapshot)
    assert error.value.status_code == 409 and saved == before


def test_missing_definition_does_not_rebind_the_command_or_install_a_spell(monkeypatch):
    saved = {'spell_name': '魔法飞弹', **execution_identity_fields('魔法飞弹')}
    monkeypatch.delitem(SPELL_REGISTRY, '魔法飞弹')
    with pytest.raises(HTTPException, match='待处理记录已保留'):
        saved_spell_name(saved)
    assert saved['spell_name'] == '魔法飞弹'


def test_unreviewed_and_explicit_modern_spells_do_not_acquire_a_pin():
    assert execution_identity_fields('Healing Word') == {}
    assert execution_identity_fields('Magic Missile', {'rules_version': '5e_2024'}) == {}
