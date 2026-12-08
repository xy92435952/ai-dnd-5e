"""Build a viewer-specific Chronicle and public, durable character honors."""
from collections import defaultdict, deque
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.deps import can_user_see_log, serialize_log
from models import GameLog, Module
from schemas.chronicle import (
    LEGACY_LIMIT, CharacterLegacyEntry, ChronicleHeader, ChronicleHighlight,
    ChronicleHonor, ChronicleStats, SessionChronicle, legacy_entries,
)
from services.campaign_visibility_service import public_log_entry
from services.character_appearance_service import appearance_fields
from services.character_control_service import character_operator
from services.character_roster import CharacterRoster
from services.dnd_rules import get_life_state
from services.gameplay_domain import public_gameplay_state


def _dict(value):
    return value if isinstance(value, dict) else {}


def _party_visible(visibility):
    return visibility.get('scope') in (None, 'party', 'public') and not visibility.get('visible_to_user_ids')


def _rolls(dice):
    """Read selected d20s. Damage rolls and unchosen advantage dice are not checks."""
    if not dice.get('attack_already_logged'):
        attack = _dict(dice.get('attack'))
        if attack:
            yield attack.get('d20'), attack.get('actor_id')
        elif type(dice.get('attack')) is int:
            yield dice['attack'], dice.get('actor_id')
        elif not dice.get('auto_fail'):
            yield dice.get('d20'), dice.get('actor_id')
    for key in ('check', 'save', 'saving_throw', 'concentration_check'):
        roll = _dict(dice.get(key))
        if not roll.get('auto_fail'):
            yield roll.get('d20'), roll.get('character_id') or roll.get('actor_id')
    for key in ('saving_throws', 'targets'):
        rows = dice.get(key)
        if isinstance(rows, list):
            for row in rows:
                target = _dict(row)
                save = _dict(target.get('save') or target.get('saving_throw'))
                if not save.get('auto_fail'):
                    yield save.get('d20'), target.get('target_id') or target.get('character_id')


def _property_activations(dice):
    props = dice.get('prop_results')
    if isinstance(props, list) and props:
        return len(props)
    if dice.get('kind') != 'prop':
        return 0
    if 'prop_activated' in dice:
        return int(dice['prop_activated'] is True)
    return int(_dict(dice.get('check')).get('success') is True or bool(dice.get('shared_damage_rolls')))


def _add_subdued(dice, subdued, kind):
    combat_id = str(dice.get('combat_id') or '')
    ids = dice.get('surrendered_ids') if kind == 'parley' else []
    if not isinstance(ids, list):
        ids = []
    if not ids and dice.get('target_id'):
        ids = [dice['target_id']]
    subdued[(combat_id, kind)].update(str(target) for target in ids if target)


def _scan_logs(logs, session, user_id, viewer_characters):
    stats = ChronicleStats()
    highlights = deque(maxlen=8)
    public_achievements = defaultdict(set)
    subdued = defaultdict(set)
    total_logs = 0
    for log in logs:
        if log.visibility is not None and not isinstance(log.visibility, dict):
            continue
        if not can_user_see_log(log, user_id):
            continue
        visibility = _dict(log.visibility)
        scope = visibility.get('scope')
        if scope not in (None, 'public', 'party', 'private', 'group'):
            continue
        if scope == 'group' and not visibility.get('visible_to_user_ids'):
            continue
        total_logs += 1
        shared = _party_visible(visibility)
        dice = _dict(log.dice_result)
        kind = dice.get('kind')
        actor = dice.get('actor_character_id') or dice.get('character_id') or dice.get('actor_id')
        moments = []
        for value, roll_actor in _rolls(dice):
            if type(value) is not int or value not in (1, 20):
                continue
            moment = f'nat{value}'
            field = f'{moment}_count'
            setattr(stats, field, getattr(stats, field) + 1)
            moments.append(moment)
            if shared and (roll_actor or actor):
                public_achievements[str(roll_actor or actor)].add(moment)
        if log.role == 'whisper' and (kind == 'passive_whisper' or log.log_type == 'skill_whisper'):
            moments.append('whisper')
            if shared:
                stats.whispers_revealed += 1
        activated_props = _property_activations(dice)
        if activated_props:
            moments.append('prop')
            stats.props_triggered += activated_props
        if kind == 'parley' and dice.get('success') is True:
            moments.append('parley')
            _add_subdued(dice, subdued, 'parley')
        if dice.get('non_lethal_capture') is True:
            moments.append('capture')
            _add_subdued(dice, subdued, 'capture')
        if not moments:
            continue
        if shared and actor:
            public_achievements[str(actor)].update(
                moment for moment in moments if moment in {'whisper', 'prop', 'parley', 'capture'}
            )
        entry = public_log_entry(serialize_log(log), session.campaign_state,
                                 viewer_character_id=viewer_characters)
        content = entry.get('content')
        if isinstance(content, str) and content.strip():
            highlights.append(ChronicleHighlight(
                id=str(log.id), kind=moments[-1], text=content.strip()[:480], private=not shared,
                created_at=entry.get('created_at'),
            ))
    return stats, highlights, public_achievements, subdued, total_logs


def _encounter_totals(raw, subdued):
    outcomes = {key: _dict(value).get('outcome') for key, value in _dict(raw.get('chronicle_encounters')).items()}
    last = _dict(raw.get('last_encounter_result'))
    combat_id = str(last.get('combat_id') or '')
    if combat_id:
        outcomes[combat_id] = last.get('outcome')
    subdued_total = sum(len(targets) for targets in subdued.values())
    # Older saves may only have the final public encounter summary.
    for kind, key in (('capture', 'captive_names'), ('parley', 'surrendered_names')):
        names = last.get(key)
        if isinstance(names, list):
            documented = len(subdued.get((combat_id, kind), set()) | subdued.get(('', kind), set()))
            subdued_total += max(0, len(names) - documented)
    return sum(outcome in ('victory', 'objective_success') for outcome in outcomes.values()), subdued_total


def _campaign_status(session, raw, characters):
    if characters and all(get_life_state(char) == 'dead' for char in characters):
        return '全队覆没'
    graph = _dict(raw.get('location_graph'))
    locations = [_dict(node) for node in graph.get('nodes', []) if _dict(node).get('source') == 'module_scene']
    current = graph.get('current_location_id')
    last = _dict(raw.get('last_encounter_result'))
    wins_here = any(_dict(row).get('location_id') == current
                    and _dict(row).get('outcome') in ('victory', 'objective_success')
                    for row in _dict(raw.get('chronicle_encounters')).values())
    wins_here |= bool(last.get('scene_id') == current and last.get('outcome') == 'objective_success')
    if not session.combat_active and (raw.get('campaign_completed') is True
            or (locations and locations[-1].get('id') == current and wins_here)):
        return '凯旋结案'
    return '探索推进中'


def _honor(character, achievements, can_write, session_id, receipt):
    life_state = get_life_state(character)
    title = next((title for kind, title in (
        ('parley', '兵不血刃的调停官'), ('capture', '留刃的擒敌者'), ('prop', '战场机关的破局者'),
        ('nat20', '破晓天命掷骰者'), ('whisper', '聆听星界低语之人'),
    ) if kind in achievements), '远行卷册的见证者')
    hp_max = _dict(character.derived).get('hp_max')
    hurt = type(hp_max) is int and character.hp_current < hp_max
    scar = ('死门关前的焦痕' if life_state != 'alive' or (hurt and character.hp_current * 2 <= hp_max)
            else '逆命裂痕' if 'nat1' in achievements
            else '征尘留下的剑痕' if hurt else '暗金誓约印记')
    engraved = receipt or next((row for row in legacy_entries(character) if row['session_id'] == session_id), None)
    return ChronicleHonor(
        character_id=str(character.id), name=character.name, race=character.race,
        char_class=character.char_class, level=character.level, life_state=life_state,
        portrait=appearance_fields(character)['portrait'],
        suggested_title=engraved['title'] if engraved else title,
        suggested_scar=engraved['scar'] if engraved else scar,
        already_commemorated=engraved is not None,
        can_commemorate=can_write and (life_state != 'dead' or engraved is not None),
    )


async def build_chronicle(db, session, user_id):
    module = await db.get(Module, session.module_id)
    characters = [char for char in await CharacterRoster(db, session).party() if char.session_id == session.id]
    writeable = set()
    for char in characters:
        if session.is_multiplayer:
            operator = await character_operator(db, session, char)
            allowed = operator == user_id and (not char.user_id or char.user_id == user_id)
        else:
            allowed = session.user_id == user_id and (not char.user_id or char.user_id == user_id)
        if allowed:
            writeable.add(str(char.id))
    visible_state = public_gameplay_state(session)
    logs = await db.scalars(select(GameLog).where(GameLog.session_id == session.id)
                            .order_by(GameLog.created_at, GameLog.id))
    stats, highlights, achievements, subdued, total_logs = _scan_logs(logs, session, user_id, writeable)
    raw = _dict(session.game_state)
    victories, stats.enemies_subdued = _encounter_totals(raw, subdued)
    commemorations = _dict(raw.get('chronicle_commemorations'))
    timeline = list(highlights)
    for milestone in visible_state['progression']['milestones']:
        if milestone['achieved']:
            timeline.append(ChronicleHighlight(
                id=f"milestone:{milestone['id']}", kind='milestone', text=f"达成里程碑「{milestone['title']}」。",
                created_at=milestone.get('achieved_at'),
            ))
    timeline.sort(key=lambda entry: (entry.created_at is None, entry.created_at or ''))
    chronicle = SessionChronicle(
        header=ChronicleHeader(
            session_id=str(session.id), module_name=module.name if module else '未命名冒险',
            campaign_status=_campaign_status(session, raw, characters),
            elapsed_minutes=visible_state['world']['clock']['elapsed_minutes'],
            total_logs=total_logs, combat_victories=victories,
        ),
        stats=stats, highlights=timeline[-8:],
        party_honors=[_honor(char, achievements[str(char.id)], str(char.id) in writeable, str(session.id),
                             commemorations.get(str(char.id))) for char in characters],
    )
    return chronicle, {str(char.id): char for char in characters}


def award_legacy(character, header, honor):
    rows = legacy_entries(character)
    if honor.already_commemorated:
        return None
    entry = CharacterLegacyEntry(
        id=str(uuid5(NAMESPACE_URL, f'chronicle:{header.session_id}:{character.id}')),
        session_id=header.session_id, module_name=header.module_name,
        title=honor.suggested_title, scar=honor.suggested_scar,
        summary=f'{character.name}在「{header.module_name}」的冒险中留下了这枚印记。',
        awarded_at=datetime.now(timezone.utc).isoformat(),
    )
    character.chronicle_legacy = [*rows, entry.model_dump()][-LEGACY_LIMIT:]
    flag_modified(character, 'chronicle_legacy')
    honor.already_commemorated = True
    return {'title': entry.title, 'scar': entry.scar}
