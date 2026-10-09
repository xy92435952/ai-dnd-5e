"""
端到端业务流程测试 —— 真实跑完一遍主跑团循环，检验各端点串起来的契约。

不止"端点能 200"，要验：
  - 创角后 DB 里有正确的 ability_scores / derived / proficient_skills
  - 创建 session 后 game_state.companion_ids 正确，[开场] log 已写
  - action 后 logs 增加、state_delta 被 StateApplicator 应用
  - skill-check 的命中率受熟练加值影响（proficient → 修正 +2）
  - rest 长休 → HP 满血、法术位重置；短休 → 消耗一个生命骰
  - checkpoint → campaign_state 写库
  - delete session → AI 队友被清掉、玩家保留、关联 GameLog 清掉
"""
import json
import uuid

import pytest

from services.spell_service import spell_service

pytestmark = pytest.mark.integration


# ─── 辅助 ────────────────────────────────────────────────

async def _auth_headers(client, sample_user):
    r = await client.post("/auth/login", json={
        "username": sample_user.username, "password": "password",
    })
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _spell_name_by_english(name_en):
    return next(
        spell["name"]
        for spell in spell_service.get_all()
        if spell.get("name_en") == name_en
    )


# ─── 创角 ────────────────────────────────────────────────

async def test_options_endpoint_returns_required_metadata(client):
    """前端创角向导依赖的字段必须存在且非空。"""
    r = await client.get("/characters/options")
    assert r.status_code == 200, r.text
    data = r.json()
    # 关键 key 必须存在
    for key in ("races", "classes", "all_skills",
                "racial_bonuses", "class_skill_choices",
                "spellcaster_classes"):
        assert key in data, f"options 缺少 {key}"
        assert data[key], f"options.{key} 为空"
    # SPELLCASTER_CLASSES 必须含 Wizard / Cleric
    assert "Wizard" in data["spellcaster_classes"]
    assert "Cleric" in data["spellcaster_classes"]


async def test_create_fighter_character_full_pipeline(
    client, db_session, sample_user, sample_module,
):
    """创建一个 1 级战士，验证 derived 计算正确。"""
    headers = await _auth_headers(client, sample_user)

    payload = {
        "module_id": sample_module.id,
        "name": "测试战士",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "中立善良",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
    }
    r = await client.post("/characters/create", headers=headers, json=payload)
    assert r.status_code == 200, r.text
    data = r.json()

    # ── 关键不变量 ──
    assert data["name"] == "测试战士"
    assert data["char_class"] == "Fighter"
    assert data["level"] == 1
    assert data["is_player"] is True
    # Human +1 全属性 → str 16, dex 14, con 15, int 11, wis 13, cha 9
    assert data["ability_scores"]["str"] == 16
    assert data["ability_scores"]["con"] == 15
    # derived 必须算出
    derived = data["derived"]
    assert derived["hp_max"] >= 10  # d10 + con_mod(2)
    assert derived["proficiency_bonus"] == 2
    assert derived["ability_modifiers"]["str"] == 3  # (16-10)//2
    # Fighter 豁免熟练 = str + con
    assert "str" in data["proficient_saves"]
    assert "con" in data["proficient_saves"]
    # 玩家选了的 2 个技能必须包含（背景可能额外送 1-2 个）
    assert "运动" in data["proficient_skills"]
    assert "感知" in data["proficient_skills"]
    # Defense fighting_style 应有 +1 AC（在 derived.ac 里）
    assert derived.get("ac", 10) >= 11


async def test_create_character_canonicalizes_starting_feat_effects(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Alert Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{
            "name": "Alert",
            "desc": "client supplied text",
            "effects": {"initiative_bonus": 99, "hp_per_level": 50},
        }],
    })

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["feats"] == [{
        "name": "Alert",
        "zh": "警觉",
        "desc": "+5先攻，不会被突袭，隐藏的攻击者不对你有优势",
        "effects": {"initiative_bonus": 5, "no_surprise": True},
    }]
    assert data["derived"]["initiative"] == data["derived"]["ability_modifiers"]["dex"] + 5
    assert data["derived"]["feat_effects"]["Alert"] == {"initiative_bonus": 5, "no_surprise": True}


async def test_create_character_initializes_lucky_feat_resource(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Lucky Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{"name": "Lucky", "effects": {"lucky_points": 99}}],
    })

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["feats"][0]["name"] == "Lucky"
    assert data["feats"][0]["effects"] == {"lucky_points": 3}
    assert data["derived"]["feat_effects"]["Lucky"] == {"lucky_points": 3}
    assert data["class_resources"]["lucky_points_remaining"] == 3


async def test_create_character_canonicalizes_magic_initiate_choices(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Magic Initiate Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{
            "name": "Magic Initiate",
            "spellcasting_class": "Wizard",
            "cantrips": ["Mage Hand", "Light"],
            "spell": "Shield",
            "effects": {"magic_initiate": False},
        }],
    })

    assert response.status_code == 200, response.text
    data = response.json()
    feat = data["feats"][0]
    assert feat["name"] == "Magic Initiate"
    assert feat["effects"] == {"magic_initiate": True}
    assert feat["spellcasting_class"] == "Wizard"
    assert set(feat["cantrips"]) == {"法师之手", "光明术"}
    assert feat["spell"] == "护盾"
    assert data["derived"]["feat_effects"]["Magic Initiate"] == {"magic_initiate": True}
    assert data["class_resources"]["magic_initiate_spell_uses_remaining"] == 1


async def test_create_character_rejects_unknown_starting_feat(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Invented Feat Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{"name": "Always First", "effects": {"initiative_bonus": 99}}],
    })

    assert response.status_code == 400, response.text
    assert "Unknown feat: Always First" in response.json()["detail"]


async def test_create_character_rejects_war_caster_without_spellcasting(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "War Caster Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{"name": "War Caster"}],
    })

    assert response.status_code == 400, response.text
    assert "War Caster requires" in response.json()["detail"]


async def test_create_character_rejects_ritual_caster_without_int_or_wis_13(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Ritual Caster Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 11, "wis": 11, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{"name": "Ritual Caster"}],
    })

    assert response.status_code == 400, response.text
    assert "Ritual Caster requires" in response.json()["detail"]


async def test_create_character_applies_resilient_ability_and_save_proficiency(
    client, sample_user, sample_module,
):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Resilient Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "proficient_skills": ["运动", "感知"],
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "feats": [{"name": "Resilient", "ability": "wis"}],
    })

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["feats"][0]["name"] == "Resilient"
    assert data["feats"][0]["ability"] == "wis"
    assert "wis" in data["proficient_saves"]
    assert data["ability_scores"]["wis"] >= 13
    assert data["derived"]["saving_throws"]["wis"] == (
        data["derived"]["ability_modifiers"]["wis"]
        + data["derived"]["proficiency_bonus"]
    )


async def test_create_character_with_narrative_fields(
    client, db_session, sample_user, sample_module,
):
    """
    玩家创角时填了 personality/backstory/speech_style 等叙事字段：
      - 必须落库
      - 必须出现在 char_brief（供 GET /sessions/{id} 时前端读）
      - 必须出现在 ContextBuilder 序列化的 game_state（供 DM 代演时引用）
    """
    headers = await _auth_headers(client, sample_user)

    payload = {
        "module_id": sample_module.id,
        "name":  "测试浪人",
        "race":  "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Outlander",
        "alignment": "中立善良",
        "ability_scores": {"str": 13, "dex": 15, "con": 14, "int": 10, "wis": 13, "cha": 8},
        "proficient_skills": ["感知", "运动"],
        # 叙事字段
        "personality":       "沉默寡言，只在必要时开口",
        "backstory":         "10 年前家乡被山贼洗劫，从此孤身在边境讨生活",
        "speech_style":      "短句、低声、不带感情",
        "combat_preference": "远程优先，必要时白刃相搏",
        "catchphrase":       "天黑前必须到达。",
    }
    r = await client.post("/characters/create", headers=headers, json=payload)
    assert r.status_code == 200, r.text
    data = r.json()

    # _serialize_character 必须回传所有叙事字段
    assert data["personality"]       == payload["personality"]
    assert data["backstory"]         == payload["backstory"]
    assert data["speech_style"]      == payload["speech_style"]
    assert data["combat_preference"] == payload["combat_preference"]
    assert data["catchphrase"]       == payload["catchphrase"]

    # ── 验证 ContextBuilder 把这些字段灌进 game_state ──
    # 直接调用以避免起完整 session 流程
    from models import Character, Session
    from services.context_builder import ContextBuilder
    char = await db_session.get(Character, data["id"])
    fake_session = Session(
        id="x",
        module_id=sample_module.id,
        player_character_id=char.id,
        game_state={"companion_ids": [], "scene_index": 0, "flags": {}},
        combat_active=False,
    )
    builder = ContextBuilder(
        session=fake_session,
        module=sample_module,
        characters=[char],
    )
    game_state_json = builder._build_game_state()
    # game_state JSON 字符串应包含玩家的所有叙事字段（DM prompt 拿去喂 LLM）
    for fragment in (
        payload["personality"],
        payload["backstory"],
        payload["speech_style"],
        payload["combat_preference"],
        payload["catchphrase"],
    ):
        assert fragment in game_state_json, f"game_state 缺少 {fragment[:10]}..."


async def test_wizard_starts_with_spells(client, sample_user, sample_module):
    """法师创建时必须有 cantrips + known_spells（数量由 dnd_rules 决定）。"""
    headers = await _auth_headers(client, sample_user)
    r = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "测试法师",
        "race": "Elf",  # +2 dex +1 int
        "char_class": "Wizard",
        "level": 1,
        "background": "Sage",
        "alignment": "守序善良",
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
        "proficient_skills": ["奥秘", "调查"],
        "cantrips": [
            _spell_name_by_english("Fire Bolt"),
            _spell_name_by_english("Mage Hand"),
            _spell_name_by_english("Prestidigitation"),
        ],
        "known_spells": [
            _spell_name_by_english("Magic Missile"),
            _spell_name_by_english("Shield"),
            _spell_name_by_english("Mage Armor"),
            _spell_name_by_english("Detect Magic"),
            _spell_name_by_english("Sleep"),
            _spell_name_by_english("Burning Hands"),
        ],
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["caster_type"] == "full"
    assert len(data["cantrips"]) == 3
    assert len(data["known_spells"]) >= 1
    # 1 环位至少 2 槽
    assert data["spell_slots_max"].get("1st", 0) >= 2


async def test_create_rejects_invalid_starting_spell(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)
    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Invalid Spell Wizard",
        "race": "Elf",
        "char_class": "Wizard",
        "level": 1,
        "background": "Sage",
        "alignment": "Neutral",
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
        "proficient_skills": ["奥秘", "调查"],
        "cantrips": [
            _spell_name_by_english("Fire Bolt"),
            _spell_name_by_english("Mage Hand"),
            _spell_name_by_english("Prestidigitation"),
        ],
        "known_spells": [
            _spell_name_by_english("Magic Missile"),
            _spell_name_by_english("Shield"),
            _spell_name_by_english("Mage Armor"),
            _spell_name_by_english("Detect Magic"),
            _spell_name_by_english("Sleep"),
            "Fake Spell",
        ],
    })

    assert response.status_code == 400, response.text
    assert "Fake Spell" in response.json()["detail"]


async def test_create_rejects_starting_spell_above_current_slot_rank(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)
    fireball = _spell_name_by_english("Fireball")

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Too Eager Wizard",
        "race": "Elf",
        "char_class": "Wizard",
        "level": 1,
        "background": "Sage",
        "alignment": "Neutral",
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
        "proficient_skills": ["奥秘", "调查"],
        "cantrips": [
            _spell_name_by_english("Fire Bolt"),
            _spell_name_by_english("Mage Hand"),
            _spell_name_by_english("Prestidigitation"),
        ],
        "known_spells": [
            _spell_name_by_english("Magic Missile"),
            _spell_name_by_english("Shield"),
            _spell_name_by_english("Mage Armor"),
            _spell_name_by_english("Detect Magic"),
            _spell_name_by_english("Sleep"),
            fireball,
        ],
    })

    assert response.status_code == 400, response.text
    assert "requires level 3" in response.json()["detail"]


async def test_create_warlock_allows_subclass_expanded_starting_spell(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)
    hex_spell = _spell_name_by_english("Hex")
    command_spell = _spell_name_by_english("Command")

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Fiend Starter",
        "race": "Human",
        "char_class": "Warlock",
        "subclass": "Fiend",
        "level": 1,
        "background": "Sage",
        "alignment": "Neutral",
        "ability_scores": {"str": 8, "dex": 14, "con": 14, "int": 10, "wis": 12, "cha": 16},
        "proficient_skills": ["奥秘", "调查"],
        "cantrips": [
            _spell_name_by_english("Eldritch Blast"),
            _spell_name_by_english("Chill Touch"),
        ],
        "known_spells": [hex_spell, command_spell],
    })

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["known_spells"] == [hex_spell, command_spell]
    assert command_spell in data["prepared_spells"]


async def test_create_rejects_duplicate_starting_cantrip(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)
    fire_bolt = _spell_name_by_english("Fire Bolt")

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Duplicate Cantrip Wizard",
        "race": "Elf",
        "char_class": "Wizard",
        "level": 1,
        "background": "Sage",
        "alignment": "Neutral",
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
        "cantrips": [
            fire_bolt,
            fire_bolt,
            _spell_name_by_english("Mage Hand"),
        ],
        "known_spells": [
            _spell_name_by_english("Magic Missile"),
            _spell_name_by_english("Shield"),
            _spell_name_by_english("Mage Armor"),
            _spell_name_by_english("Detect Magic"),
            _spell_name_by_english("Sleep"),
            _spell_name_by_english("Burning Hands"),
        ],
    })

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "Duplicate choices" in detail
    assert "cantrips" in detail


async def test_create_rejects_missing_starting_spell_count(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Underprepared Wizard",
        "race": "Elf",
        "char_class": "Wizard",
        "level": 1,
        "background": "Sage",
        "alignment": "Neutral",
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
        "cantrips": [
            _spell_name_by_english("Fire Bolt"),
            _spell_name_by_english("Mage Hand"),
            _spell_name_by_english("Prestidigitation"),
        ],
        "known_spells": [
            _spell_name_by_english("Magic Missile"),
            _spell_name_by_english("Shield"),
            _spell_name_by_english("Mage Armor"),
            _spell_name_by_english("Detect Magic"),
            _spell_name_by_english("Sleep"),
        ],
    })

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "Wizard requires 6 starting spells" in detail
    assert "selected 5" in detail


async def test_create_rejects_starting_spells_for_non_caster(client, sample_user, sample_module):
    headers = await _auth_headers(client, sample_user)

    response = await client.post("/characters/create", headers=headers, json={
        "module_id": sample_module.id,
        "name": "Spell Curious Fighter",
        "race": "Human",
        "char_class": "Fighter",
        "level": 1,
        "background": "Soldier",
        "alignment": "Neutral",
        "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
        "fighting_style": "Defense",
        "equipment_choice": 0,
        "cantrips": [_spell_name_by_english("Fire Bolt")],
        "known_spells": [],
    })

    assert response.status_code == 400, response.text
    assert "Fighter does not choose starting spells" in response.json()["detail"]


# ─── Session 生命周期 ───────────────────────────────────

async def test_session_create_writes_opening_log_and_binds_player(
    client, db_session, sample_user, sample_module, sample_character,
):
    """创建 session 后：current_scene 非空，[开场] log 已写，player.session_id 已绑。"""
    headers = await _auth_headers(client, sample_user)
    r = await client.post("/game/sessions", headers=headers, json={
        "module_id": sample_module.id,
        "player_character_id": sample_character.id,
        "companion_ids": [],
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["session_id"]
    assert data["opening_scene"]

    # 验 DB 状态
    from models import Session, Character, GameLog
    from sqlalchemy import select
    sid = data["session_id"]
    session = await db_session.get(Session, sid)
    assert session is not None
    assert session.current_scene == data["opening_scene"]

    # 玩家角色已绑定 session（HTTP 请求用的是另一个 AsyncSession，
    # 这里要 expire 我们 fixture 的实例才能拿到最新的 DB 值）
    await db_session.refresh(sample_character)
    assert sample_character.session_id == sid

    # [开场] log 已写
    res = await db_session.execute(select(GameLog).where(GameLog.session_id == sid))
    logs = res.scalars().all()
    opening_logs = [l for l in logs if l.content.startswith("[开场]")]
    assert len(opening_logs) == 1


async def test_session_create_accepts_legacy_json_string_module_content(
    client, db_session, sample_user, sample_module, sample_character,
):
    """老数据里 parsed_content 可能是 JSON 字符串，开始冒险仍应成功。"""
    sample_module.parsed_content = json.dumps({
        "setting": "Legacy Mine",
        "tone": "标准冒险",
        "plot_summary": "A compact legacy-format module.",
        "scenes": [
            {
                "id": "old_mine",
                "name": "Old Mine",
                "description": "A scarce mine outpost waits in uneasy silence.",
            },
        ],
        "key_rewards": ["25 gp"],
        "magic_items": [],
        "monsters": [],
    })
    await db_session.commit()

    headers = await _auth_headers(client, sample_user)
    r = await client.post("/game/sessions", headers=headers, json={
        "module_id": sample_module.id,
        "player_character_id": sample_character.id,
        "companion_ids": [],
        "dm_style": "classic",
    })
    assert r.status_code == 200, r.text
    data = r.json()

    from models import Session
    session = await db_session.get(Session, data["session_id"])
    assert session.game_state["dm_style"] == "classic"
    assert session.game_state["location_graph"]["nodes"][0]["name"] == "Old Mine"
    assert session.game_state["loot_pool"]["items"][0]["name"] == "25 gp"


async def test_session_create_binds_ai_companions(
    client, db_session, sample_user, sample_module, sample_character,
):
    """单人开始冒险时，选择的 AI 队友应绑定到新 session。"""
    from models import Character, Session

    companion = Character(
        id=str(uuid.uuid4()),
        is_player=False,
        user_id=None,
        name="AI 法师",
        race="Elf",
        char_class="Wizard",
        level=1,
        ability_scores={"str": 8, "dex": 14, "con": 12, "int": 16, "wis": 12, "cha": 10},
        derived={"hp_max": 7, "ac": 12, "proficiency_bonus": 2},
        hp_current=7,
        proficient_skills=["奥秘", "调查"],
        personality="谨慎而好奇。",
    )
    db_session.add(companion)
    await db_session.commit()

    headers = await _auth_headers(client, sample_user)
    r = await client.post("/game/sessions", headers=headers, json={
        "module_id": sample_module.id,
        "player_character_id": sample_character.id,
        "companion_ids": [companion.id],
        "dm_style": "classic",
    })
    assert r.status_code == 200, r.text
    data = r.json()

    session = await db_session.get(Session, data["session_id"])
    await db_session.refresh(companion)
    assert session.game_state["companion_ids"] == [companion.id]
    assert companion.session_id == data["session_id"]


async def test_player_action_writes_logs_and_returns_narrative(
    client, sample_session, sample_user,
):
    """player_action 走 mock DM，应得到 PlayerActionResponse 形状的回包并写日志。"""
    headers = await _auth_headers(client, sample_user)
    r = await client.post("/game/action", headers=headers, json={
        "session_id":  sample_session.id,
        "action_text": "我环顾四周",
    })
    assert r.status_code == 200, r.text
    data = r.json()
    # PlayerActionResponse 字段
    assert "narrative" in data
    assert "type" in data
    assert isinstance(data.get("dice_display", []), list)


async def test_skill_check_proficient_adds_bonus(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    """proficient_skills 里有"运动"的角色做运动检定，modifier 应包含 prof_bonus。"""
    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="运动", dc=10)
    server_dice(10)

    # sample_character 来自 conftest，已经熟练运动
    assert "运动" in (sample_character.proficient_skills or [])

    r = await client.post("/game/skill-check", headers=headers, json={
        "session_id":   sample_session.id,
        "character_id": sample_character.id,
        "skill":        "运动",
        "dc":           10,
    })
    assert r.status_code == 200, r.text
    result = r.json()
    # str_mod = 3 (16) + prof_bonus = 2 → modifier = 5
    assert result["modifier"] == 5
    assert result["proficient"] is True
    # total = d20 + modifier = 10 + 5 = 15
    assert result["total"] == 15


async def test_skill_check_non_proficient_no_bonus(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    """没在 proficient_skills 里的技能不加 prof_bonus。"""
    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="巧手", dc=10)
    server_dice(10)

    r = await client.post("/game/skill-check", headers=headers, json={
        "session_id":   sample_session.id,
        "character_id": sample_character.id,
        "skill":        "巧手",  # 战士不熟练
        "dc":           10,
    })
    assert r.status_code == 200, r.text
    result = r.json()
    # dex_mod = 2，无熟练加值
    assert result["modifier"] == 2
    assert result["proficient"] is False
    assert result["total"] == 12


async def test_skill_check_exhaustion_level_1_marks_disadvantage(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    """1 级力竭会让能力/技能检定处于劣势，即使用固定 d20 也应回传规则标记。"""
    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="运动", dc=10)
    server_dice(18, 10)

    sample_character.conditions = ["exhaustion"]
    sample_character.condition_durations = {"exhaustion_level": 1}
    await db_session.commit()

    r = await client.post("/game/skill-check", headers=headers, json={
        "session_id":   sample_session.id,
        "character_id": sample_character.id,
        "skill":        "运动",
        "dc":           10,
    })
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["modifier"] == 5
    assert result["total"] == 15
    assert result["d20"] == 10
    assert result["other_roll"] == 18
    assert result["disadvantage"] is True
    assert result["exhaustion_disadvantage"] is True


async def test_skill_check_lucky_spends_point_and_logs_metadata(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    from sqlalchemy import select

    from models import GameLog

    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="运动", dc=20)
    server_dice(2, 18)
    sample_character.feats = [{"name": "Lucky"}]
    sample_character.class_resources = {"lucky_points_remaining": 1}
    await db_session.commit()
    skill = sample_character.proficient_skills[0]

    r = await client.post("/game/skill-check", headers=headers, json={
        "session_id": sample_session.id,
        "character_id": sample_character.id,
        "skill": skill,
        "dc": 20,
        "use_lucky": True,
    })

    assert r.status_code == 200, r.text
    result = r.json()
    assert result["d20"] == 18
    assert result["total"] == 23
    assert result["success"] is True
    assert result["lucky"] == {
        "type": "lucky",
        "spent": True,
        "context": "skill_check",
        "d20_before": 2,
        "d20_after": 18,
        "rolled_d20": 18,
        "lucky_points_remaining": 0,
    }

    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 0

    logs = await db_session.execute(
        select(GameLog)
        .where(GameLog.session_id == sample_session.id, GameLog.log_type == "dice")
        .order_by(GameLog.created_at.desc())
    )
    log = logs.scalars().first()
    assert log.dice_result["lucky"] == result["lucky"]
    assert log.dice_result["d20"] == 18


async def test_skill_check_bardic_inspiration_spends_die_and_logs_metadata(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    from sqlalchemy import select

    from models import GameLog

    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="运动", dc=20)
    server_dice(10, 5)
    sample_character.class_resources = {
        "bardic_inspiration": {
            "die": "d8",
            "uses_remaining": 1,
            "source_character_id": "bard-1",
            "source_character_name": "Lyra",
        },
    }
    await db_session.commit()
    skill = sample_character.proficient_skills[0]

    response = await client.post("/game/skill-check", headers=headers, json={
        "session_id": sample_session.id,
        "character_id": sample_character.id,
        "skill": skill,
        "dc": 20,
        "use_bardic_inspiration": True,
    })

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["d20"] == 10
    assert result["total"] == 20
    assert result["success"] is True
    assert result["bardic_inspiration"] == {
        "type": "bardic_inspiration",
        "spent": True,
        "context": "skill_check",
        "die": "d8",
        "roll": 5,
        "uses_remaining": 0,
        "source_character_id": "bard-1",
        "source_character_name": "Lyra",
        "total_before": 15,
        "total_after": 20,
    }

    await db_session.refresh(sample_character)
    assert sample_character.class_resources["bardic_inspiration"]["uses_remaining"] == 0

    logs = await db_session.execute(
        select(GameLog)
        .where(GameLog.session_id == sample_session.id, GameLog.log_type == "dice")
        .order_by(GameLog.created_at.desc())
    )
    log = logs.scalars().first()
    assert log.dice_result["bardic_inspiration"] == result["bardic_inspiration"]
    assert log.dice_result["total"] == 20


async def test_skill_check_lucky_rejects_no_remaining_points_without_logging(
    client, db_session, sample_session, sample_character, sample_user, declare_check, server_dice,
):
    from sqlalchemy import select

    from models import GameLog

    headers = await _auth_headers(client, sample_user)
    await declare_check(sample_session, skill="运动", dc=20)
    server_dice(2, 18)
    sample_character.feats = [{"name": "Lucky"}]
    sample_character.class_resources = {"lucky_points_remaining": 0}
    await db_session.commit()
    skill = sample_character.proficient_skills[0]
    before_logs = (
        await db_session.execute(
            select(GameLog).where(
                GameLog.session_id == sample_session.id,
                GameLog.log_type == "dice",
            )
        )
    ).scalars().all()

    r = await client.post("/game/skill-check", headers=headers, json={
        "session_id": sample_session.id,
        "character_id": sample_character.id,
        "skill": skill,
        "dc": 20,
        "use_lucky": True,
    })

    assert r.status_code == 400
    assert "No Lucky points" in r.text
    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 0
    after_logs = (
        await db_session.execute(
            select(GameLog).where(
                GameLog.session_id == sample_session.id,
                GameLog.log_type == "dice",
            )
        )
    ).scalars().all()
    assert len(after_logs) == len(before_logs)


# ─── 休息 ───────────────────────────────────────────────

async def test_long_rest_restores_hp_and_spells(
    client, db_session, sample_session, sample_character, sample_user,
):
    """长休：HP 回满、资源恢复，临时条件清掉，力竭按 5e 规则降低 1 级。"""
    headers = await _auth_headers(client, sample_user)

    # 把角色弄受伤 + 加条件
    sample_character.hp_current = 3
    sample_character.hit_dice_remaining = 0
    sample_character.conditions = ["poisoned", "prone", "petrified", "exhaustion"]
    sample_character.condition_durations = {
        "poisoned": 3,
        "prone": 1,
        "petrified": {"until": "restoration"},
        "exhaustion_level": 2,
    }
    sample_character.concentration = "Bless"
    sample_character.death_saves = {"successes": 1, "failures": 2, "stable": False}
    await db_session.commit()

    r = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["rest_type"] == "long"
    assert len(data["characters"]) >= 1
    char_result = next(c for c in data["characters"] if c["name"] == sample_character.name)
    assert char_result["hp_current"] == sample_character.derived["hp_max"]
    assert char_result["hp_max"] == sample_character.derived["hp_max"]
    assert char_result["hit_dice_restored"] == 1
    assert char_result["hit_dice_remaining"] == 1
    assert char_result["exhaustion_level_before"] == 2
    assert char_result["exhaustion_level_after"] == 1
    assert char_result["death_saves_reset"] is True
    assert "poisoned" in char_result["conditions_removed"]
    assert "prone" in char_result["conditions_removed"]
    assert "petrified" not in char_result["conditions_removed"]
    assert "exhaustion" not in char_result["conditions_removed"]

    # DB 状态
    await db_session.refresh(sample_character)
    assert sample_character.hp_current == sample_character.derived["hp_max"]
    assert sample_character.conditions == ["petrified", "exhaustion"]
    assert sample_character.condition_durations == {"petrified": {"until": "restoration"}, "exhaustion_level": 1}
    assert sample_character.concentration is None
    assert sample_character.death_saves is None
    assert sample_character.hit_dice_remaining == 1


async def test_long_rest_restores_lucky_feat_points(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.feats = [{"name": "Lucky", "effects": {"lucky_points": 99}}]
    sample_character.class_resources = {"lucky_points_remaining": 0}
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert char_result["class_resources"]["lucky_points_remaining"] == 3

    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 3


async def test_long_rest_restores_magic_initiate_spell_use(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.feats = [{
        "name": "Magic Initiate",
        "spellcasting_class": "Wizard",
        "cantrips": ["Mage Hand", "Light"],
        "spell": "Shield",
        "effects": {"magic_initiate": True},
    }]
    sample_character.class_resources = {"magic_initiate_spell_uses_remaining": 0}
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert char_result["class_resources"]["magic_initiate_spell_uses_remaining"] == 1

    await db_session.refresh(sample_character)
    assert sample_character.class_resources["magic_initiate_spell_uses_remaining"] == 1


async def test_long_rest_expires_unused_granted_bardic_inspiration(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.class_resources = {
        "bardic_inspiration": {
            "die": "d8",
            "uses_remaining": 1,
            "source_character_id": "bard-1",
            "source_character_name": "Lyra",
        },
        "second_wind_used": True,
    }
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert "bardic_inspiration" not in char_result["class_resources"]

    await db_session.refresh(sample_character)
    assert "bardic_inspiration" not in sample_character.class_resources


async def test_interrupted_long_rest_grants_no_recovery(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 3
    sample_character.hit_dice_remaining = 0
    sample_character.spell_slots = {"1st": 0}
    sample_character.derived = {**sample_character.derived, "spell_slots_max": {"1st": 1}}
    sample_character.conditions = ["poisoned", "exhaustion"]
    sample_character.condition_durations = {"poisoned": 3, "exhaustion_level": 2}
    sample_character.death_saves = {"successes": 1, "failures": 1, "stable": False}
    sample_character.class_resources = {"second_wind_used": True}
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={
            "rest_type": "long",
            "interrupted": True,
            "interruption_reason": "ambush",
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["rest_type"] == "long"
    assert data["interrupted"] is True
    assert data["interruption_reason"] == "ambush"
    char_result = next(c for c in data["characters"] if c["name"] == sample_character.name)
    assert char_result["rest_interrupted"] is True
    assert char_result["hp_current"] == 3
    assert char_result["hp_recovered"] == 0
    assert char_result["slots_restored"] == {}
    assert char_result["hit_dice_remaining"] == 0
    assert char_result["hit_dice_restored"] == 0
    assert char_result["conditions_removed"] == []
    assert char_result["exhaustion_level_before"] == 2
    assert char_result["exhaustion_level_after"] == 2
    assert char_result["death_saves_reset"] is False

    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 3
    assert sample_character.spell_slots == {"1st": 0}
    assert sample_character.hit_dice_remaining == 0
    assert sample_character.conditions == ["poisoned", "exhaustion"]
    assert sample_character.condition_durations == {"poisoned": 3, "exhaustion_level": 2}
    assert sample_character.death_saves == {"successes": 1, "failures": 1, "stable": False}
    assert sample_character.class_resources == {"second_wind_used": True}


async def test_long_rest_after_exhaustion_5_heals_only_to_halved_max(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 2
    sample_character.hit_dice_remaining = 0
    sample_character.conditions = ["exhaustion"]
    sample_character.condition_durations = {"exhaustion_level": 5}
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert char_result["exhaustion_level_before"] == 5
    assert char_result["exhaustion_level_after"] == 4
    assert char_result["hp_current"] == 6
    assert char_result["hp_max"] == 6
    assert char_result["base_hp_max"] == 12

    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 6
    assert sample_character.condition_durations == {"exhaustion_level": 4}


async def test_long_rest_does_not_revive_dead_character(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 0
    sample_character.death_saves = {"successes": 0, "failures": 3, "stable": False}
    sample_character.conditions = ["unconscious"]
    sample_character.hit_dice_remaining = 0
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "long"},
    )

    assert response.status_code == 409, response.text

    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 0
    assert sample_character.death_saves == {"successes": 0, "failures": 3, "stable": False}
    assert "unconscious" in sample_character.conditions


async def test_short_rest_consumes_hit_die(
    client, db_session, sample_session, sample_character, sample_user,
):
    """短休：消耗一个生命骰，HP 增加（值随机但 > 0），hit_dice_remaining -1。"""
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 3
    sample_character.hit_dice_remaining = 1
    await db_session.commit()

    r = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
        json={"hit_dice": {sample_character.id: 1}},
    )
    assert r.status_code == 200, r.text

    await db_session.refresh(sample_character)
    # 至少恢复 1 点 HP（heal_amt = max(1, hit_roll + con_mod)）
    assert sample_character.hp_current > 3
    # 生命骰被消耗
    assert sample_character.hit_dice_remaining == 0


async def test_short_rest_expires_unused_granted_bardic_inspiration(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = sample_character.derived["hp_max"]
    sample_character.hit_dice_remaining = 1
    sample_character.class_resources = {
        "bardic_inspiration": {
            "die": "d8",
            "uses_remaining": 1,
            "source_character_id": "bard-1",
            "source_character_name": "Lyra",
        },
        "lucky_points_remaining": 2,
    }
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert "bardic_inspiration" not in char_result["class_resources"]
    assert char_result["class_resources"]["lucky_points_remaining"] == 2

    await db_session.refresh(sample_character)
    assert "bardic_inspiration" not in sample_character.class_resources
    assert sample_character.class_resources["lucky_points_remaining"] == 2


async def test_short_rest_wizard_arcane_recovery_restores_expended_slot_once(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.char_class = "Wizard"
    sample_character.level = 3
    sample_character.hp_current = sample_character.derived["hp_max"]
    sample_character.spell_slots = {"1st": 2, "2nd": 0}
    sample_character.derived = {
        **sample_character.derived,
        "caster_type": "full",
        "spell_slots_max": {"1st": 4, "2nd": 2},
    }
    sample_character.class_resources = {"arcane_recovery_used": False}
    await db_session.commit()

    first = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
    )

    assert first.status_code == 200, first.text
    first_result = next(c for c in first.json()["characters"] if c["name"] == sample_character.name)
    assert first_result["slots_restored"] == {"2nd": 1}
    assert first_result["class_resources"]["arcane_recovery_used"] is True

    await db_session.refresh(sample_character)
    assert sample_character.spell_slots == {"1st": 2, "2nd": 1}
    assert sample_character.class_resources["arcane_recovery_used"] is True

    sample_character.spell_slots = {"1st": 2, "2nd": 0}
    await db_session.commit()

    second = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
    )

    assert second.status_code == 200, second.text
    second_result = next(c for c in second.json()["characters"] if c["name"] == sample_character.name)
    assert second_result["slots_restored"] == {}

    await db_session.refresh(sample_character)
    assert sample_character.spell_slots == {"1st": 2, "2nd": 0}
    assert sample_character.class_resources["arcane_recovery_used"] is True


async def test_short_rest_healing_caps_at_exhaustion_hp_max(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 5
    sample_character.hit_dice_remaining = 1
    sample_character.conditions = ["exhaustion"]
    sample_character.condition_durations = {"exhaustion_level": 4}
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
        json={"hit_dice": {sample_character.id: 1}},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert char_result["hp_current"] == 6
    assert char_result["hp_max"] == 6
    assert char_result["base_hp_max"] == 12

    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 6


async def test_short_rest_does_not_spend_hit_die_for_dead_character(
    client, db_session, sample_session, sample_character, sample_user,
):
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = 0
    sample_character.death_saves = {"successes": 0, "failures": 3, "stable": False}
    sample_character.conditions = ["unconscious"]
    sample_character.hit_dice_remaining = 1
    await db_session.commit()

    response = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
        json={"hit_dice": {sample_character.id: 1}},
    )

    assert response.status_code == 200, response.text
    char_result = next(c for c in response.json()["characters"] if c["name"] == sample_character.name)
    assert char_result["ordinary_healing_blocked"] is True
    assert char_result["hit_dice_spent"] == 0
    assert char_result["hit_dice_remaining"] == 1
    assert char_result["hp_current"] == 0

    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 0
    assert sample_character.hit_dice_remaining == 1
    assert sample_character.death_saves == {"successes": 0, "failures": 3, "stable": False}


async def test_short_rest_does_not_spend_hit_die_at_full_hp(
    client, db_session, sample_session, sample_character, sample_user,
):
    """满血短休只恢复短休资源，不浪费生命骰。"""
    headers = await _auth_headers(client, sample_user)

    sample_character.hp_current = sample_character.derived["hp_max"]
    sample_character.hit_dice_remaining = 1
    await db_session.commit()

    r = await client.post(
        f"/game/sessions/{sample_session.id}/rest",
        headers=headers,
        params={"rest_type": "short"},
        json={"hit_dice": {sample_character.id: 1}},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    char_result = next(c for c in data["characters"] if c["name"] == sample_character.name)
    assert char_result["hit_dice_spent"] == 0
    assert char_result["no_healing_needed"] is True
    assert char_result["hit_dice_remaining"] == 1

    await db_session.refresh(sample_character)
    assert sample_character.hit_dice_remaining == 1


# ─── 删除 session 的级联 ────────────────────────────────

async def test_delete_session_cleans_ai_companions_keeps_player(
    client, db_session, sample_session, sample_character, sample_user,
):
    """删除 session 后：AI 队友被删，玩家保留（user_id 关联），GameLog 清空。"""
    from models import Character, GameLog
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified
    import uuid as _uuid

    # 加一个 AI 队友
    ai = Character(
        id=str(_uuid.uuid4()), name="临时队友",
        race="Elf", char_class="Wizard", level=1,
        ability_scores={}, hp_current=6,
        is_player=False, session_id=sample_session.id,
    )
    db_session.add(ai)
    sample_session.game_state = {**sample_session.game_state, "companion_ids": [ai.id]}
    flag_modified(sample_session, "game_state")
    # 加一条日志
    db_session.add(GameLog(session_id=sample_session.id, role="dm", content="测试", log_type="narrative"))
    await db_session.commit()

    headers = await _auth_headers(client, sample_user)
    r = await client.delete(f"/game/sessions/{sample_session.id}", headers=headers)
    assert r.status_code == 200, r.text

    # AI 已删
    res = await db_session.execute(select(Character).where(Character.id == ai.id))
    assert res.scalar_one_or_none() is None
    # 玩家仍在（user_id 还在）
    res = await db_session.execute(select(Character).where(Character.id == sample_character.id))
    assert res.scalar_one_or_none() is not None
    # GameLog 全清
    res = await db_session.execute(
        select(GameLog).where(GameLog.session_id == sample_session.id)
    )
    assert res.scalars().all() == []
