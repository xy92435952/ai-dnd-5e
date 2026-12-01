"""New learning uses campaign policy; saved spell names and receipts stay intact."""
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.spell_sources import SpellSourcePolicy
from services.spell_identity_service import identity_for_catalog_spell
from services.spell_reference_service import reference_identity

POLICY_KEY = 'spell_source_policy'


def source_policy(value=None):
    return value if isinstance(value, SpellSourcePolicy) else SpellSourcePolicy.model_validate({} if value is None else value)


def effective_spell_sources(session=None, character=None):
    if session is not None:
        from services.gameplay_domain import read_gameplay_state
        return read_gameplay_state(session).rules.spell_sources
    saved = (getattr(character, 'class_resources', None) or {}).get(POLICY_KEY)
    try:
        return source_policy(saved)
    except ValidationError as exc:
        raise HTTPException(409, '角色的法术来源配置不受支持，请先修复存档。') from exc


def learning_source_error(names, policy=None, *, catalog=None):
    from services.spell_service import SPELL_REGISTRY
    policy = source_policy(policy)
    catalog = SPELL_REGISTRY if catalog is None else catalog
    # Exact current localized names plus official English aliases; existing
    # class/level/known-spell validation still owns eligibility and duplicates.
    for name in names:
        entry = catalog.get(name, {})
        identity = identity_for_catalog_spell(name, entry)
        if not identity and entry.get('rules_version', '5e_2014') == '5e_2014':
            identity = reference_identity(name)
        if identity and not set(identity['books']).intersection(policy.allowed_books):
            return f'本团未启用【{name}】所属的法术来源（{", ".join(identity["books"])}）；不能新学习或替换为此法术。已学法术保留。'
    return None


def feat_spell_names(feats):
    # Call after normalizing feats so legacy field aliases cannot bypass policy.
    return [name for feat in feats or [] if isinstance(feat, dict) and feat.get('name') in {'Magic Initiate', 'Artificer Initiate'}
            for name in [*(feat.get('cantrips') or []), feat.get('cantrip'), feat.get('spell')] if name]


def validate_generated_party_sources(companions, policy):
    # Validate the whole generated batch before adding/flushing any character.
    from services.spell_reference_service import SpellReferenceIndex
    references = SpellReferenceIndex()
    for companion in companions:
        try:
            references.validate_saved_choices(companion.get('known_spells'))
            references.validate_saved_choices(companion.get('cantrips'))
        except ValueError as exc:
            raise HTTPException(422, f'生成的队友重复选择了同一法术，请重新生成。{exc}') from exc
        error = learning_source_error([*(companion.get('known_spells') or []),
            *(companion.get('cantrips') or [])], policy)
        if error:
            raise HTTPException(422, f'生成的队友法术不符合本团规则，请重新生成。{error}')
