"""One learning budget for ordinary Bard spells and 2014 Magical Secrets."""
from copy import deepcopy

from fastapi import HTTPException

from schemas.magical_secrets import MagicalSecrets
from services import magical_secrets_learning_service as secrets
from services.spell_reference_service import character_spell_index, SpellReferenceIndex


def bard_spell_details(spell_service):
    # The runtime class array is not sufficient: it currently mislabels Misty
    # Step as Bard. Keep existing saves; new choices use the reviewed base list.
    index = SpellReferenceIndex()
    return [spell for spell in spell_service.get_all()
            if secrets._is_reviewed_bard_spell(index, spell['name'], spell)]


def initialize(character, selections=None, *, policy=None):
    if selections:
        return secrets.select_grants(character, selections, policy=policy)
    try:
        if secrets.field(character, 'multiclass_info'):
            raise ValueError('魔法奥秘暂不能按多职业总等级分配，请使用单职业诗人。')
        index = character_spell_index(character)
        return secrets._plan(character, MagicalSecrets(), secrets._flat_lists(character, index))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc


def advance(*, character, new_level, next_spell_slots_max, learned_spells, learned_cantrips,
            replacements, selections=None, policy=None):
    from services.character_leveling_service import _advance_spell_learning, CharacterLevelingError
    from services.spell_service import spell_service
    try:
        index = character_spell_index(character)
        row = secrets.record(character) or MagicalSecrets()
        secrets._inventory(character, index, row)
        if len(replacements or []) > 1:
            raise HTTPException(400, '普通法术与魔法奥秘每次升级共用一次替换名额。')
        current = deepcopy(character)
        ordinary_replacements = list(replacements or [])
        requested_replacement = ordinary_replacements[0] if ordinary_replacements else None
        if requested_replacement and set(index.choices(learned_spells)) & {
                index.canonical(requested_replacement['old_spell']), index.canonical(requested_replacement['new_spell'])}:
            raise HTTPException(400, '替换涉及的法术不能在同次升级中再次学习。')
        secret_ids = {slot.spell_id for grant in row.grants.values() for slot in grant.slots}
        if requested_replacement and index.identity_id(requested_replacement['old_spell']) in secret_ids:
            changed = secrets.replace_secret(character, requested_replacement['old_spell'],
                requested_replacement['new_spell'], next_level=new_level, policy=policy)
            current.update({key:changed[key] for key in ('known_spells','cantrips','class_resources')})
            row = MagicalSecrets.model_validate(changed['class_resources'][secrets.KEY])
            ordinary_replacements = []
        details = bard_spell_details(spell_service)
        learning = _advance_spell_learning(cls_key='Bard', old_level=character['level'], new_level=new_level,
            subclass=character.get('subclass'), next_spell_slots_max=next_spell_slots_max,
            known_spells=current['known_spells'], cantrips=current['cantrips'],
            learned_spells=learned_spells, learned_cantrips=learned_cantrips,
            spell_replacements=ordinary_replacements,
            available_class_spells=[s for s in details if s['level'] > 0],
            available_class_cantrips=[s['name'] for s in details if s['level'] == 0],
            identity_record=current['class_resources'].get('spell_identity_record'))
        future = {**current, 'level':new_level, 'known_spells':learning['known_spells'], 'cantrips':learning['cantrips']}
        base = secrets._plan(future, row, {'known_spells':learning['known_spells'], 'cantrips':learning['cantrips']})
        future.update({key:base[key] for key in ('known_spells','cantrips','class_resources')})
        plan = secrets.select_grants(future, selections, policy=policy) if selections else base
        return {**learning, 'known_spells':plan['known_spells'], 'cantrips':plan['cantrips'],
                'spell_replacements':list(replacements or []), secrets.KEY:plan['class_resources'][secrets.KEY]}
    except HTTPException as exc:
        raise CharacterLevelingError(exc.status_code, str(exc.detail)) from exc
    except (ValueError, TypeError) as exc:
        raise CharacterLevelingError(409, str(exc)) from exc


def apply_plan(character, plan):
    for key in ('known_spells','cantrips','class_resources'):
        setattr(character, key, deepcopy(plan[key]))
    character.prepared_spells = list(character.known_spells or [])
