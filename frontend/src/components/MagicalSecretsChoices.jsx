import './RacialCantripChoice.css'

export default function MagicalSecretsChoices({ plan, disabled, onChange }) {
  if (!plan?.active || !plan.groups.length) return null
  const picked = Object.entries(plan.selected).flatMap(([id, choices]) => (choices || []).map((name, index) => ({ id, name, index })))
  return <div className="magical-secrets-choices" aria-label="魔法奥秘选择">
    {plan.groups.map(group => <div className="racial-cantrip-choice" key={group.id}>
      <h3>{group.label}</h3>
      <p>{group.counts_against_known ? '占用已知法术表中的两个名额，即使选择戏法也一样。' : '额外两项，不占普通已知法术或戏法名额。'} 使用魅力施法。</p>
      {group.saved.length ? <p>已学：{group.saved.map(spell => spell.name).join('、')}</p> : <>
        <label>本组选择
          <select disabled={disabled} value={group.selected === null ? '' : 'choose'} onChange={event => {
            const next = { ...plan.selected }
            if (event.target.value) next[group.id] = ['', '']
            else delete next[group.id]
            onChange(next)
          }}>
            <option value="">暂不选择，可在角色卡继续</option>
            <option value="choose">现在选择两项</option>
          </select>
        </label>
        {group.selected !== null && <>
          <p>本组最多{group.max_spell_level}环，也可选择戏法。只显示当前已核实并收录的法术。</p>
          {[0,1].map(index => <label key={index}>{group.label} · 法术 {index + 1}
            <select disabled={disabled} value={group.selected[index] || ''} onChange={event => {
              const next = [...group.selected]; next[index] = event.target.value
              onChange({ ...plan.selected, [group.id]:next })
            }}>
              <option value="">请选择法术</option>
              {group.selected[index] && !group.options.some(spell => spell.name === group.selected[index])
                && <option value={group.selected[index]}>{group.selected[index]}（当前不可选）</option>}
              {group.options.map(spell => <option key={spell.spell_id} value={spell.name}
                disabled={picked.some(other => other.name === spell.name && (other.id !== group.id || other.index !== index))}>
                {spell.name} · {spell.level ? `${spell.level}环` : '戏法'}{spell.unavailable ? '（暂不可自动结算）' : ''}
              </option>)}
            </select>
          </label>)}
          {group.options.filter(spell => spell.unavailable && group.selected.includes(spell.name)).map(spell =>
            <p role="status" key={spell.name}>{spell.name}：{spell.unavailable}。仍可保存学习选择。</p>)}
        </>}
      </>}
    </div>)}
    {plan.error && <p role="alert">{plan.error}</p>}
  </div>
}
