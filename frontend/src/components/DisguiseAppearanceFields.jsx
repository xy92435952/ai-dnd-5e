import { maxDisguiseAccessories } from '../utils/disguise'

export default function DisguiseAppearanceFields({ draft, onChange, disabled, allowModel = false, items = [] }) {
  const changes = draft.item_changes || []
  const accessories = draft.illusory_accessories || []
  const setAccessories = (next) => onChange({ ...draft, illusory_accessories: next })
  const setItem = (itemId, change) => {
    const others = changes.filter(item => item.item_id !== itemId)
    onChange({ ...draft, item_changes: change ? [...others, { item_id: itemId, ...change }] : others })
  }
  return <>
    <label>高度变化（英寸）
      <input type="number" min={-12} max={12} required value={draft.height_inches} disabled={disabled}
        onChange={event => onChange({ ...draft, height_inches: event.target.value })} />
    </label>
    <label>体态
      <select value={draft.build} disabled={disabled}
        onChange={event => onChange({ ...draft, build: event.target.value })}>
        <option value="same">原体态</option><option value="slimmer">纤细</option><option value="broader">宽厚</option>
      </select>
    </label>
    <label>装束
      <select value={draft.outfit} disabled={disabled}
        onChange={event => onChange({ ...draft, outfit: event.target.value })}>
        <option value="ordinary">原装束</option><option value="traveler">旅行斗篷</option>
        <option value="formal">整洁礼服</option><option value="plain">朴素便装</option>
        <option value="custom">自定义外观</option>
        {allowModel && <option value="ai">让 AI 选择装束</option>}
      </select>
    </label>
    {draft.outfit === 'custom' && <label>外观描述
      <input type="text" maxLength={200} required value={draft.appearance_description ?? ''} disabled={disabled}
        placeholder="脸部、衣物、护甲或随身物品"
        onChange={event => onChange({ ...draft, appearance_description: event.target.value })} />
    </label>}
    {(items.length > 0 || changes.length > 0) && <details>
      <summary>改变随身物品外观</summary>
      {items.map(item => {
        const change = changes.find(row => row.item_id === item.item_id)
        return <div key={item.item_id}>
          <label>{item.name}的外观轮廓
            <select value={change?.outline || ''} disabled={disabled || (!change && changes.length >= 12)}
              onChange={event => setItem(item.item_id, event.target.value
                ? { outline: event.target.value, description: change?.description || '' } : null)}>
              <option value="">保持原样</option>
              <option value="same">只改变外观细节</option>
              <option value="larger">看起来更大</option>
              <option value="smaller">看起来更小</option>
            </select>
          </label>
          {change && <label>{item.name}的外观描述
            <input type="text" maxLength={200} required value={change.description} disabled={disabled}
              onChange={event => setItem(item.item_id, { outline: change.outline, description: event.target.value })} />
          </label>}
        </div>
      })}
      {changes.filter(change => !items.some(item => item.item_id === change.item_id)).map(change =>
        <button key={change.item_id} type="button" className="btn-ghost" disabled={disabled}
          onClick={() => setItem(change.item_id, null)}>移除已变化的物品选择</button>)}
    </details>}
    <details>
      <summary>新增幻象配饰</summary>
      {accessories.map((description, index) => <div key={index}>
        <label>配饰 {index + 1} 的外观
          <input type="text" maxLength={200} required value={description} disabled={disabled}
            placeholder="例如一顶银边帽"
            onChange={event => setAccessories(accessories.map((row, i) => i === index ? event.target.value : row))} />
        </label>
        <button type="button" className="btn-ghost" disabled={disabled} aria-label={`移除配饰 ${index + 1}`}
          onClick={() => setAccessories(accessories.filter((_, i) => i !== index))}>移除</button>
      </div>)}
      <button type="button" className="btn-ghost" disabled={disabled || accessories.length >= maxDisguiseAccessories}
        onClick={() => setAccessories([...accessories, ''])}>添加配饰</button>
    </details>
  </>
}
