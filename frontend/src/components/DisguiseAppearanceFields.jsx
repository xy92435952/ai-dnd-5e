export default function DisguiseAppearanceFields({ draft, onChange, disabled, allowModel = false }) {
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
  </>
}
