import { useState } from 'react'

export default function WeaponBondPanel({ character, busy, disabled, onBind, onRecall }) {
  const [selection, setSelection] = useState('0')
  const [replaceId, setReplaceId] = useState('')
  const weapons = character.equipment?.weapons || []
  const bonds = character.class_resources?.weapon_bonds || []
  const pending = character.class_resources?.pending_weapon_bond
  const selected = weapons[Number(selection)]
  const alreadyBound = selected && bonds.some(b => b.weapon_id === selected.instance_id)
  const replacement = bonds.some(b => b.weapon_id === replaceId) ? replaceId : ''
  const blocked = busy || disabled || Boolean(character.pending_activity_command)
  const canBind = !blocked && selected && !alreadyBound && (bonds.length < 2 || replacement)
  const bind = mode => onBind({ item_name: selected.name,
    item_index: weapons.slice(0, Number(selection)).filter(w => w.name === selected.name).length,
    mode, ...(replacement ? { replace_weapon_id: replacement } : {}) })
  return <section className="inventory-section" aria-label="奥法骑士武器绑定">
    <h3>武器绑定 · {bonds.length}/2</h3>
    <p>仪式需要一小时，可随短休进行。绑定武器可从同一位面召回空手；战斗中消耗附赠动作。</p>
    {bonds.map((bond, index) => <div key={bond.weapon_id}>
      <span>{index + 1}. {bond.name}</span>{' '}
      <button type="button" className="btn-ghost" disabled={blocked} onClick={() => onRecall(bond.weapon_id)}
        aria-label={`召回绑定武器 ${index + 1} ${bond.name}`}>召回</button>
    </div>)}
    {pending && <p role="status">下次休息仪式：{pending.name}。被打断时保留原有绑定。{' '}
      <button type="button" disabled={blocked} onClick={() => onBind({ mode: 'cancel' })}>取消仪式安排</button>
    </p>}
    <label>仪式武器 <select aria-label="仪式武器" value={selection} disabled={blocked} onChange={e => setSelection(e.target.value)}>
      {weapons.map((weapon, index) => <option key={weapon.instance_id || index} value={String(index)}>
        {index + 1}. {weapon.zh || weapon.name}{weapon.quantity > 1 ? `（${weapon.quantity}把中绑定1把）` : ''}
      </option>)}
    </select></label>{' '}
    {bonds.length > 0 && <label>替换旧绑定 <select aria-label="替换旧绑定" value={replacement} disabled={blocked} onChange={e => setReplaceId(e.target.value)}>
      <option value="">{bonds.length < 2 ? '保留旧绑定' : '请选择一个旧绑定'}</option>
      {bonds.map((b, index) => <option key={b.weapon_id} value={b.weapon_id}>{index + 1}. {b.name}</option>)}
    </select></label>}
    {alreadyBound && <p>这把武器已绑定，可选择另一把武器。</p>}
    <div className="inventory-item-actions">
      <button type="button" className="btn-gold" disabled={!canBind} onClick={() => bind('ritual')}>进行仪式（1小时）</button>
      <button type="button" className="btn-ghost" disabled={!canBind} onClick={() => bind('during_rest')}>随下次休息绑定</button>
    </div>
  </section>
}
