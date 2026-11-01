import './RacialCantripChoice.css'

export default function RacialCantripChoice({ options = [], value, onChange, disabled }) {
  return <div className="racial-cantrip-choice">
    <label>高等精灵种族戏法
      <select value={options.includes(value) ? value : ''} onChange={event => onChange(event.target.value)} disabled={disabled}>
        <option value="">选择一个法师戏法</option>
        {options.map(name => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>
    <p>使用智力，不占职业戏法名额，不消耗法术位。选定后保存；不会因此获得法师的法器资格。</p>
    <p>戏法的可用入口和限制以法术说明为准，部分效果仍需叙事裁定。</p>
  </div>
}
