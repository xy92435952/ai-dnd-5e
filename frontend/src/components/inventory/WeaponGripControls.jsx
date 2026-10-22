export default function WeaponGripControls({ character, disabled, onChange }) {
  const options = character?.derived?.weapon_grip_options || []
  if (!options.length) return null
  return <section aria-label="双用武器攻击方式" className="inventory-section">
    <h4>双用武器</h4>
    <p>选择攻击时的持握方式，不消耗动作或物品交互。双手攻击需要另一只空手；投掷仍使用单手伤害。</p>
    {options.map(option => {
      const item = character.equipment?.weapons?.[option.item_index]
      if (!item || item.name !== option.item_name) return null
      return <label key={item.instance_id || `${option.item_index}:${item.name}`}>
        {item.zh || item.name}{' '}
        <select aria-label={`${item.zh || item.name}攻击持握方式`} value={option.grip} disabled={disabled}
          onChange={event => onChange({ item_name: item.name, item_index: option.item_index,
            item_snapshot: item, grip: event.target.value })}>
          <option value="one_handed">单手 · {option.one_handed_dice}</option>
          <option value="two_handed">双手 · {option.two_handed_dice}</option>
        </select>
      </label>
    })}
  </section>
}
