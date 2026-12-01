"""Author-verified monster spell grants, fixed costs, and NPC usage records."""
from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from schemas.monster_spellcasting import MonsterSpellGrant
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_component_service import spell_components_after_waiver
from services.spell_reference_service import canonical_spell_name
from services.spell_service import spell_service
from services.stoneskin_presence_service import explicit_world_npc_id

_GRANTS = TypeAdapter(list[MonsterSpellGrant])
SPENT_FIELD = '_monster_spell_grant_spent'


def authored_spell_grants(data):
    rows = _GRANTS.validate_python(data)
    if len(rows) > 30 or len({row.id for row in rows}) != len(rows):
        raise ValueError('Monster spell grants need distinct ids')
    grants = []
    for row in rows:
        spell = spell_service.get(canonical_spell_name(row.spell))
        if (not spell or spell.get('rules_version', '5e_2014') != '5e_2014'
                or type(spell.get('level')) is not int or not spell.get('name_en')):
            raise ValueError('Monster spell grant requires a registered 2014 spell')
        base = spell['level']
        level = base if row.level is None else row.level
        if level < base or (base == 0 and level != 0):
            raise ValueError('Monster spell grant has an invalid fixed level')
        if row.waived_components:
            try:
                spell_components_after_waiver(spell, row.waived_components)
            except HTTPException as exc:
                raise ValueError(str(exc.detail)) from exc
        grants.append(row.model_copy(update={'spell':spell['name_en'], 'level':level}))
    return grants


def _spent_count(session, caster, grant):
    key = f'{grant.spell}:{grant.id}'
    state = read_gameplay_state(session)
    enemies = (session.game_state or {}).get('enemies') or []
    identity = explicit_world_npc_id(state, caster, enemies)
    local = (caster.get(SPENT_FIELD) or {}).get(key, 0)
    saved = state.adjudication.npc_spell_grant_spent.get(identity, {}).get(key, 0) if identity else 0
    # Retained encounter snapshots can predate a verified rest. After the
    # first such rest the named NPC's persistent ledger is authoritative.
    spent = saved if identity in state.adjudication.npc_last_long_rest_finished else max(local, saved)
    return state, identity, key, spent


def restore_npc_spell_grant_uses(session, state, npc_id):
    state.adjudication.npc_spell_grant_spent.pop(npc_id, None)
    game_state = session.game_state or {}
    enemies = game_state.get('enemies') or []
    for index, actor in enumerate(enemies):
        if SPENT_FIELD in actor and explicit_world_npc_id(state, actor, enemies) == npc_id:
            restored = dict(actor)
            restored.pop(SPENT_FIELD)
            session.game_state = {**game_state, 'enemies': [*enemies[:index], restored, *enemies[index + 1:]]}
            break


def available_monster_spell_grants(session, caster, spell):
    if not isinstance(caster, dict) or not caster.get('spellcasting_grants'):
        return []
    try:
        grants = authored_spell_grants(caster['spellcasting_grants'])
    except (ValidationError, ValueError):
        return []
    dc = (caster.get('derived') or {}).get('spell_save_dc', caster.get('spell_save_dc'))
    return [grant.model_copy(update={'save_dc':grant.save_dc or dc}) for grant in grants
        if grant.spell == spell.get('name_en') and (grant.save_dc or type(dc) is int and dc > 0)
        and (grant.uses_per_day is None or _spent_count(session, caster, grant)[-1] < grant.uses_per_day)]


def pay_monster_spell_grant(session, caster, grant):
    if grant.uses_per_day is None:
        return
    state, identity, key, spent = _spent_count(session, caster, grant)
    if spent >= grant.uses_per_day:
        raise HTTPException(409, '该生物已用完这项天生施法次数。')
    caster[SPENT_FIELD] = {**(caster.get(SPENT_FIELD) or {}), key:spent + 1}
    if identity:
        state.adjudication.npc_spell_grant_spent.setdefault(identity, {})[key] = spent + 1
        write_gameplay_state(session, state)


def grant_cast_is_observable(spell, grant):
    return not grant or not grant.get('waived_components') or bool(
        spell_components_after_waiver(spell, grant['waived_components']))
