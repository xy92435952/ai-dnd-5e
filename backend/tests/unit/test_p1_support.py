import pytest

from services.rule_support_service import spell_admission_error, spell_support
from services.spell_service import spell_service, SPELL_REGISTRY


@pytest.mark.parametrize('name,required', [
    ('毒液喷射', ['10尺', '体质', '1d12', '成功不受伤']),
    ('酸液飞溅', ['60尺', '5尺', '共用', '掩护']),
    ('霜能射线', ['60尺', '原施法者', '10尺', '六秒游戏时钟', '项目裁定']),
])
def test_accepted_cantrips_disclose_actual_operation_and_scope(name, required):
    spell = spell_service.get(name)
    support = spell_support(name, spell)
    assert support['status'] == 'complete' and support['combat_mode'] == 'action'
    assert spell_admission_error(name, spell) is None
    text = support['summary'] + ' '.join(support['limitations'])
    for fragment in [*required, '言语和姿势', '不需材料或法术位', '已知生物位置', '敌方自主']:
        assert fragment in text
    assert '尚未逐项完成规则验收' not in text
    assert spell_support(spell['name_en'].lower(), spell) == support


def test_first_acceptance_does_not_promote_other_cantrips():
    for name in ['Fire Bolt', 'Eldritch Blast', 'Shocking Grasp']:
        spell = next(entry for entry in SPELL_REGISTRY.values() if entry.get('name_en') == name)
        assert spell_support(name, spell)['status'] != 'complete'
