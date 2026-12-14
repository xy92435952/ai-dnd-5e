import React from 'react'
import SubclassChoiceFields from '../SubclassChoiceFields'
import MetamagicChoices from '../MetamagicChoices'
import { metamagicPlan } from '../../utils/metamagic'
import { availableSubclassChoices } from '../../utils/subclassChoices'
import { creationManeuverPlan } from '../../utils/battleMaster'
import { ABILITY_ZH, CLASS_INFO } from '../../data/dnd5e.js'
import { CharacterCreateField as Field, CharacterCreateInfoBtn as InfoBtn } from './CharacterCreateShared'

export default function CharacterCreateStepBasicsFeatures({ ctx }) {
  const {
    form,
    setForm,
    classEnKey,
    classInfo,
    showSubclass,
    subclassOptions,
    hasFightingStyle,
    multiReqs,
    multiReqMet,
    finalScores,
    multiclassEnKey,
    options,
    openModal,
    fightingStyle,
    setFightingStyle,
  } = ctx
  const subclassCoverage = options.rules_support?.subclasses?.[classEnKey]?.[form.subclass]
  const maneuvers = creationManeuverPlan(classEnKey, form, options)

  return (
    <>
      {classEnKey === 'Artificer' && (
        <div className="create-field">
          <label className="lbl" htmlFor="create-artificer-tool">额外工匠工具熟练</label>
          <select id="create-artificer-tool" className="input-fantasy" value={form.artificer_tool || ''}
            onChange={event => setForm(current => ({ ...current, artificer_tool: event.target.value }))}>
            <option value="">选择一种工匠工具</option>
            {Object.entries(options.artificer_tool_choices || {}).map(([id, name]) =>
              <option key={id} value={id}>{name}</option>)}
          </select>
          <p className="hint">职业已授予盗贼工具和修补工具熟练。起始装备包含盗贼工具。</p>
        </div>
      )}
      {showSubclass && subclassOptions.length > 0 && (
        <div className="create-field">
          <label className="lbl">
            {classInfo.subclass_label}（Lv{classInfo.subclass_unlock} 解锁）
          </label>
          <div className="sub-grid">
            {subclassOptions.map(sc => {
              const sel = form.subclass === sc.name
              return (
                <div
                  key={sc.name}
                  className={`sub-chip ${sel ? 'sel' : ''}`}
                  onClick={() => setForm(f => ({ ...f, subclass: sel ? '' : sc.name, feature_choices: {}, maneuver_choices: undefined }))}
                >
                  {sc.zh}
                </div>
              )
            })}
          </div>
          {form.char_class === '奇械师' && <div className="hint">专精记入人物志，专精能力由主持人裁定。</div>}
          {!form.subclass && <div className="hint">可跳过，稍后决定</div>}
          {subclassCoverage && <div className="hint" role="status">
            <strong>{subclassCoverage.source}</strong> · {subclassCoverage.summary}
            <div>能力阶段：{subclassCoverage.feature_levels.map(level => `${level}级`).join(' / ')}</div>
          </div>}
        </div>
      )}

      {hasFightingStyle && (
        <div className="create-field">
          <label className="lbl">战斗风格</label>
          <div className="fstyle-grid">
            {(options.fighting_style_classes?.[classEnKey]?.styles || []).map(style => {
              const sel = fightingStyle === style
              const info = options.fighting_styles?.[style] || {}
              return (
                <div
                  key={style}
                  className={`fstyle-card ${sel ? 'sel' : ''}`}
                  onClick={() => {
                    const nextStyle = sel ? '' : style
                    setFightingStyle(nextStyle)
                    setForm(current => {
                      if (current.feature_choices?.additional_fighting_style !== nextStyle) return current
                      const feature_choices = { ...current.feature_choices }
                      delete feature_choices.additional_fighting_style
                      return { ...current, feature_choices }
                    })
                  }}
                >
                  <div className="n">{info.zh || style}</div>
                  <div className="d">{info.desc}</div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <SubclassChoiceFields choices={availableSubclassChoices(options.subclass_feature_choices, classEnKey, form.subclass, form.level, {}, fightingStyle)}
        value={form.feature_choices} onChange={feature_choices => setForm(f => ({ ...f, feature_choices }))} />
      <MetamagicChoices plan={metamagicPlan(classEnKey, form.level, form.metamagic_choices)} options={options.metamagic_options}
        onChange={metamagic_choices => setForm(f => ({ ...f, metamagic_choices }))} />

      {maneuvers.active && <fieldset className="create-field">
        <legend className="lbl">已学战技（{maneuvers.selected.length}/{maneuvers.count}）</legend>
        <p className="hint">按角色等级选择战技；7、10、15级学习新战技时，还可替换一项旧战技。</p>
        <div className="fstyle-grid">
          {maneuvers.choices.map(option => <label className="fstyle-card" key={option.id}>
            <input type="checkbox" aria-label={`学习战技 ${option.name || option.id}`}
              checked={maneuvers.selected.includes(option.id)}
              disabled={!maneuvers.selected.includes(option.id) && maneuvers.selected.length >= maneuvers.count}
              onChange={() => setForm(current => {
                const selected = creationManeuverPlan(classEnKey, current, options).selected
                return { ...current, maneuver_choices: selected.includes(option.id)
                  ? selected.filter(id => id !== option.id) : [...selected, option.id] }
              })} />
            <span className="n">{option.name || option.id}</span><span className="d">{option.desc}</span>
          </label>)}
        </div>
      </fieldset>}

      {classEnKey !== 'Artificer' && <div className="create-multiclass">
        <div
          className="create-multiclass-toggle"
          data-enabled={form.multiclassEnabled ? 'true' : 'false'}
          onClick={() => setForm(f => ({ ...f, multiclassEnabled: !f.multiclassEnabled }))}
        >
          <div className="create-multiclass-checkbox">
            {form.multiclassEnabled && '\u2713'}
          </div>
          <span className="create-multiclass-label">
            启用双职业
          </span>
          <span className="create-multiclass-optional">（可选）</span>
        </div>

        {form.multiclassEnabled && (
          <div className="create-multiclass-panel">
            <div className="create-multiclass-fields">
              <Field label="第二职业">
                <div className="create-multiclass-class-row">
                  <select
                    className="input-fantasy create-multiclass-select"
                    data-selected={form.multiclass_class ? 'true' : 'false'}
                    value={form.multiclass_class}
                    onChange={e => setForm(f => ({ ...f, multiclass_class: e.target.value }))}
                  >
                    <option value="">选择职业</option>
                    {options.classes.filter(c => c !== form.char_class && c !== '奇械师' && c !== 'Artificer').map(c => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                  {multiclassEnKey && CLASS_INFO[multiclassEnKey] && (
                    <InfoBtn onClick={() => openModal('class', multiclassEnKey)} />
                  )}
                </div>
              </Field>
              <Field label="副职等级">
                <input
                  type="number"
                  min={1}
                  max={Math.max(1, 20 - form.level)}
                  value={form.multiclass_level}
                  onChange={e => setForm(f => ({ ...f, multiclass_level: +e.target.value || 1 }))}
                  className="input-fantasy create-multiclass-level-input"
                />
              </Field>
            </div>
            {form.multiclass_class && Object.keys(multiReqs).length > 0 && (
              <div
                className="create-multiclass-requirements"
                data-met={multiReqMet ? 'true' : 'false'}
              >
                <span className="create-multiclass-requirements-title">
                  {multiReqMet ? '\u2713 已满足' : '\u2717 未满足'} 入门要求：
                </span>
                {Object.entries(multiReqs).map(([ab, min]) => {
                  const met = (finalScores[ab] || 0) >= min
                  return (
                    <span
                      key={ab}
                      className="create-multiclass-requirement"
                      data-met={met ? 'true' : 'false'}
                    >
                      {ABILITY_ZH[ab] || ab}&gt;={min}（当前{finalScores[ab] || 8}）
                    </span>
                  )
                })}
              </div>
            )}
            {!form.multiclass_class && (
              <p className="create-multiclass-empty">
                选择第二职业后将显示入门属性要求
              </p>
            )}
          </div>
        )}
      </div>}
    </>
  )
}
