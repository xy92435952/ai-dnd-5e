from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_module_access
from models import Character, Module, Session
from services.spell_source_policy_service import effective_spell_sources, source_policy, learning_source_error, feat_spell_names, POLICY_KEY
from schemas.character_requests import CreateCharacterRequest
from schemas.chronicle import legacy_entries
from services.character_creation_service import (
    CharacterCreationError,
    build_character_languages,
    build_proficient_skills,
    build_starting_equipment,
    normalize_fighting_style,
)
from services.character_feat_service import (
    apply_resilient_ability_bonuses,
    CharacterFeatError,
    feat_resource_defaults,
    magic_initiate_spell_options,
    normalize_starting_feats,
    resilient_ability_choices,
    validate_feat_prerequisites,
)
from services.character_serializer import serialize_character
from services.character_appearance_service import validate_appearance
from services.character_starting_spell_service import (
    CharacterStartingSpellError,
    validate_starting_spell_choices,
)
from services.dnd_rules import (
    BACKGROUND_FEATURES,
    CLASS_SAVE_PROFICIENCIES,
    _normalize_class,
    apply_racial_bonuses,
    calc_derived,
    get_class_resource_defaults,
)
from services.spell_service import spell_service
from services.subclass_spell_service import (
    CLERIC_DOMAIN_SPELLS, RANGER_BONUS_KNOWN_SPELLS, resolved_subclass_bonus_spell_details, subclass_bonus_spell_key,
)


async def creation_context(db, user_id, module_id, room_session_id, requested_sources=None):
    spell_sources = source_policy(requested_sources)
    result = await db.execute(select(Module).where(Module.id == module_id))
    module = result.scalar_one_or_none()
    if not module:
        raise HTTPException(404, "模组不存在")
    if room_session_id:
        from services.room_character_setup_service import require_room_module

        if user_id is None:
            raise HTTPException(401, "请先登录")
        room_module = await require_room_module(db, room_session_id, user_id)
        if room_module.id != module.id:
            raise HTTPException(403, "模组不属于该房间")
        spell_sources = effective_spell_sources(await db.get(Session, room_session_id))
        if requested_sources is not None and requested_sources != spell_sources:
            raise HTTPException(409, '角色必须使用房间的法术来源配置，请刷新建角信息。')
    elif user_id is not None:
        assert_module_access(module, user_id)
    if module.parse_status != "done":
        raise HTTPException(400, "模组尚未解析完成，请稍后再试")
    return module, spell_sources


async def build_player_character(*, db, req: CreateCharacterRequest, user_id, spell_sources) -> Character:
    """Apply every creation rule to a transient character before persistence."""
    if not (1 <= req.level <= 20):
        raise HTTPException(400, "角色等级须在 1-20 之间")

    inherited_legacy = []
    if req.inherit_from_character_id:
        veteran = await db.get(Character, req.inherit_from_character_id)
        if not user_id or veteran is None or veteran.user_id != user_id:
            raise HTTPException(403, '只能继承本人角色的人物志。')
        inherited_legacy = legacy_entries(veteran)

    base_scores = req.ability_scores.model_dump(by_alias=True)
    final_scores = apply_racial_bonuses(base_scores, req.race)
    cls_key = _normalize_class(req.char_class)
    initial_spells = req.known_spells
    if cls_key == 'Artificer':
        if req.prepared_spells is not None:
            if req.known_spells:
                raise HTTPException(400, '请只提交一份奇械师初始准备法术列表。')
            if req.artificer_tool is None:
                raise HTTPException(400, '请选择一项额外工匠工具熟练。')
            initial_spells = req.prepared_spells
    elif req.prepared_spells is not None or req.artificer_tool is not None:
        raise HTTPException(400, '这些选项仅用于奇械师建角。')

    try:
        fighting_style = normalize_fighting_style(
            cls_key=cls_key,
            class_label=req.char_class,
            level=req.level,
            fighting_style=req.fighting_style,
        )
    except CharacterCreationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    equipment_data = build_starting_equipment(
        cls_key,
        req.equipment_choice,
        background=req.background,
    )
    bg_features = BACKGROUND_FEATURES.get(req.background or "", {})
    bg_skills = bg_features.get("skills", [])
    tool_proficiencies = bg_features.get("tools", [])
    if cls_key == "Artificer":
        from services.artificer_casting_service import starting_artificer_tool_proficiencies
        tool_proficiencies = starting_artificer_tool_proficiencies(tool_proficiencies, req.artificer_tool)
    languages = build_character_languages(
        race=req.race,
        background_features=bg_features,
        bonus_languages=req.bonus_languages,
    )

    try:
        chosen_skills = build_proficient_skills(
            cls_key=cls_key,
            class_label=req.char_class,
            selected_skills=req.proficient_skills,
            background_skills=bg_skills,
        )
    except CharacterCreationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    try:
        feats = normalize_starting_feats(
            req.feats,
            magic_initiate_spell_options=magic_initiate_spell_options(spell_service) if req.feats else None,
        )
    except CharacterFeatError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    final_scores = apply_resilient_ability_bonuses(final_scores, feats)
    source_error = learning_source_error(feat_spell_names(feats), spell_sources)
    if source_error:
        raise HTTPException(400, source_error)
    save_profs = list(dict.fromkeys([
        *CLASS_SAVE_PROFICIENCIES.get(cls_key, []),
        *resilient_ability_choices(feats),
    ]))
    from services.subclass_choice_service import resolve_choices, SubclassChoiceError
    try:
        feature_choices = resolve_choices(cls_key, req.subclass, req.level, req.feature_choices, fighting_style=fighting_style)
    except SubclassChoiceError as exc:
        raise HTTPException(400, str(exc)) from exc
    derived = calc_derived(
        req.char_class,
        req.level,
        final_scores,
        req.subclass,
        fighting_style=fighting_style,
        feats=feats or None,
        equipment=equipment_data or None,
        race=req.race,
        proficient_skills=chosen_skills,
        proficient_saves=save_profs,
        feature_choices=feature_choices,
    )

    try:
        spell_choices = validate_starting_spell_choices(
            spell_service=spell_service,
            char_class=cls_key,
            subclass=req.subclass,
            level=req.level,
            derived=derived,
            cantrips=req.cantrips,
            known_spells=initial_spells,
            unrestricted_spells=req.unrestricted_spells,
            spell_sources=spell_sources,
        )
    except CharacterStartingSpellError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    prepared = list(spell_choices.get("prepared_spells", spell_choices["known_spells"]))
    subclass_key = subclass_bonus_spell_key(req.subclass)
    if cls_key != "Artificer" and subclass_key not in CLERIC_DOMAIN_SPELLS and subclass_key not in RANGER_BONUS_KNOWN_SPELLS:
        for spell in resolved_subclass_bonus_spell_details(spell_service, req.subclass, level=req.level):
            if spell["name"] not in prepared:
                prepared.append(spell["name"])

    spell_slots = dict(derived.get("spell_slots_max", {}))
    from services.racial_cantrip_service import learn as learn_racial_cantrip
    racial_cantrip = (learn_racial_cantrip(req.race, req.racial_cantrip, policy=spell_sources)
                      if req.racial_cantrip is not None else None)
    from services.dnd_subclass_progression import has_improved_minor_illusion
    from services.improved_minor_illusion_learning_service import KEY as ILLUSION_GRANT_KEY, grant_for, learned
    prospect = {'char_class': req.char_class, 'subclass': req.subclass, 'level': req.level,
        'race': req.race, 'feats': feats, 'cantrips': spell_choices['cantrips'],
        'class_resources': {'racial_cantrip': racial_cantrip} if racial_cantrip else {}}
    if has_improved_minor_illusion(prospect) or req.illusion_cantrip is not None:
        prospect['class_resources'][ILLUSION_GRANT_KEY] = grant_for(
            prospect, req.illusion_cantrip, policy=spell_sources)
    illusion_cantrip = learned(prospect)
    try:
        validate_feat_prerequisites(
            feats,
            ability_scores=final_scores,
            derived=derived,
            known_spells=spell_choices["known_spells"],
            cantrips=[*spell_choices["cantrips"], *([racial_cantrip['spell_id']] if racial_cantrip else []),
                *([illusion_cantrip['spell_id']] if illusion_cantrip else [])],
            spell_slots=spell_slots,
        )
    except CharacterFeatError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    class_resources = get_class_resource_defaults(cls_key, req.level, subclass=req.subclass)
    class_resources[POLICY_KEY] = spell_sources.model_dump()
    class_resources.update(prospect['class_resources'])
    from services.battle_master_service import initial_maneuvers
    try:
        learned_maneuvers = initial_maneuvers(cls_key, req.subclass, req.level, req.maneuver_choices)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if learned_maneuvers:
        class_resources['maneuvers_known'] = learned_maneuvers
    from services.metamagic_learning_service import learn_options
    learned_metamagic = learn_options(cls_key, req.level, req.metamagic_choices)
    if learned_metamagic:
        class_resources['metamagic_known'] = learned_metamagic
    if 'unrestricted_spells' in spell_choices:
        class_resources['third_caster_unrestricted_spells'] = spell_choices['unrestricted_spells']
    if feature_choices:
        class_resources['feature_choices'] = feature_choices
    class_resources.update(feat_resource_defaults(feats))
    from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED, with_spell_identity_record
    if cls_key == 'Artificer':
        class_resources[PREPARED_SPELLS_CONFIRMED] = True
    class_resources = with_spell_identity_record(class_resources, spell_choices.get('prepared_spells', spell_choices['known_spells']),
        spell_choices['cantrips'], feats=feats,
        unrestricted_origin='new_selection' if 'unrestricted_spells' in spell_choices else 'none')

    await validate_appearance(req, db, user_id)
    character = Character(
        gender=req.gender,
        gender_label=req.gender_label,
        appearance_description=req.appearance_description,
        portrait=req.portrait.model_dump(),
        miniature=req.miniature.model_dump(),
        chronicle_legacy=inherited_legacy,
        user_id=user_id,
        is_player=True,
        name=req.name,
        race=req.race,
        char_class=req.char_class,
        subclass=req.subclass,
        level=req.level,
        background=req.background,
        alignment=req.alignment,
        ability_scores=final_scores,
        derived=derived,
        hp_current=derived["hp_max"],
        spell_slots=spell_slots,
        known_spells=spell_choices["known_spells"],
        prepared_spells=prepared,
        cantrips=spell_choices["cantrips"],
        proficient_skills=chosen_skills,
        proficient_saves=save_profs,
        multiclass_info=req.multiclass_info,
        class_resources=class_resources,
        fighting_style=fighting_style,
        equipment=equipment_data,
        languages=languages,
        tool_proficiencies=tool_proficiencies,
        feats=feats,
        personality=req.personality,
        backstory=req.backstory,
        speech_style=req.speech_style,
        combat_preference=req.combat_preference,
        catchphrase=req.catchphrase,
    )
    from services.battle_master_service import effective_tool_proficiencies
    character.tool_proficiencies = effective_tool_proficiencies(character)
    if cls_key == 'Bard':
        from services.bard_spell_learning_service import initialize, apply_plan
        apply_plan(character, initialize(character, req.magical_secrets, policy=spell_sources))
    elif req.magical_secrets is not None:
        raise HTTPException(400, '只有诗人可以选择魔法奥秘。')
    if req.tome_cantrips is not None:
        from uuid import uuid4
        from services.pact_tome_service import grant
        # The book needs its owner's identity even in a write-free preview.
        character.id = str(uuid4())
        grant(character, req.tome_cantrips, policy=spell_sources)
    return character


async def create_player_character(
    *,
    db: AsyncSession,
    req: CreateCharacterRequest,
    user_id: str | None = None,
) -> dict:
    _, policy = await creation_context(db, user_id, req.module_id, req.room_session_id, req.spell_sources)
    character = await build_player_character(db=db, req=req, user_id=user_id, spell_sources=policy)
    db.add(character)
    await db.commit()
    await db.refresh(character)
    return serialize_character(character)
