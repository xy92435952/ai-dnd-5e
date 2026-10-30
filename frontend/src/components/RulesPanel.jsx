import './RulesPanel.css'
import { allowedSpellBooks } from '../utils/spellSources'

export default function RulesPanel({ rules, onChange, sourcesReadOnly = false }) {
  const critical = rules?.house_rules?.ability_check_critical_outcomes === true
  const books = allowedSpellBooks(rules?.spell_sources)
  const content = (
    <>
      <p>规则基础：D&amp;D 5e 2014。规则随本次冒险保存。</p>
      <div role="group" aria-label="法师法术来源">
        <strong>法师法术来源（0–4环）</strong>
        <p>PHB2014《玩家手册》始终启用。</p>
        {['XGE', 'TCE'].map(book => <label className="rules-panel-choice" key={book}>
          <input type="checkbox" checked={books.includes(book)} disabled={!onChange || sourcesReadOnly}
            onChange={event => onChange({ ...rules, spell_sources: { rules_version: '5e_2014', scope: 'wizard_0_4',
              allowed_books: ['PHB2014', 'XGE', 'TCE'].filter(item => item === 'PHB2014' ||
                (item === book ? event.target.checked : books.includes(item))) } })} />
          <span>{book === 'XGE' ? 'Xanathar 扩展法术' : 'Tasha 扩展法术'}</span>
        </label>)}
        <p className="rules-panel-note">约束已核实的0–4环法师法术；其他职业和高环的来源限制仍待补齐。已学法术保留；启用来源不会解锁尚未实现的法术或可选职业规则。</p>
      </div>
      {onChange ? (
        <label className="rules-panel-choice">
          <input type="checkbox" checked={critical} onChange={event => onChange({
            ...rules, house_rules: { ...rules.house_rules, ability_check_critical_outcomes: event.target.checked },
          })} />
          <span>房规：探索属性检定自然 20 成功、自然 1 失败</span>
        </label>
      ) : <p>探索检定大成功／大失败房规：{critical ? '已开启' : '未开启'}</p>}
      <p className="rules-panel-note">默认按检定总值与 DC 比较；此选项只影响探索属性检定，无法完成的行动仍不能成功。</p>
      <details>
        <summary>当前游戏的裁定范围</summary>
        <ul>
          <li>战斗中的敌人检视与延后回合是项目自订规则。</li>
          <li>擒抱与推撞检查触及范围和体型，擒抱还需空手。没有体型记录的旧敌人暂按中型；旧擒抱缺少来源时需 DM 核实。多个擒抱来源需逐一挣脱。</li>
          <li>反应减伤先于抗性；混合类型的固定减伤先扣武器伤害，再扣附加伤害。复杂擒抱移动、主动释放与自由叙事裁定仍需 DM 确认。</li>
          <li>休息需要安全条件与游戏时间，升级需要模组里程碑；没有里程碑的旧模组需明确导入成长资格。</li>
          <li>部分职业特性与复杂战斗规则仍有实现限制，界面未提供的操作需由 DM 裁定，叙事本身不会自动实现这些规则。</li>
        </ul>
      </details>
    </>
  )
  return onChange ? (
    <fieldset className="rules-panel">
      <legend>本团规则</legend>{content}
    </fieldset>
  ) : (
    <details className="rules-panel">
      <summary>本团规则 · D&amp;D 5e 2014{critical ? ' · 探索暴击房规开启' : ''}</summary>
      {content}
    </details>
  )
}
