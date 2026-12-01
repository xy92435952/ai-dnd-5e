import React from 'react'

export default function ArtificerInitiateChoiceFields({ value = {}, options = {}, onChange, selectClassName }) {
  const fields = [
    { key: 'cantrip', label: '奇械师入门戏法', choices: (options.cantrips || []).map(({ name }) => [name, name]) },
    { key: 'spell', label: '奇械师入门一环法术', choices: (options.spells || []).map(({ name }) => [name, name]) },
    { key: 'tool', label: '奇械师入门工匠工具', choices: Object.entries(options.tools || {}) },
  ]
  return fields.map(({ key, label, choices }) => (
    <label key={key}>
      {label}
      <select className={selectClassName} value={value[key] || ''}
        onChange={event => onChange({ ...value, [key]: event.target.value })}>
        <option value="">请选择</option>
        {choices.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
    </label>
  ))
}
