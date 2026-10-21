export default function SubclassChoiceFields({ choices, value = {}, onChange }) {
  if (!choices.length) return null
  return <fieldset className="create-field">
    <legend>子职业成长选择</legend>
    <p className="hint">已显示推荐预设，可在确认前调整。各能力的执行范围以当前规则支持说明为准。</p>
    {choices.map(([key, definition]) => <label key={key} className="lbl">
      {definition.label}（{definition.level}级）
      <select className="input-fantasy" aria-label={definition.label} value={value[key] || definition.default}
        onChange={event => onChange({ ...value, [key]: event.target.value })}>
        {definition.options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
      </select>
    </label>)}
  </fieldset>
}
