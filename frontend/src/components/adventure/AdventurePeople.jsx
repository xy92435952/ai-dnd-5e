import { useState } from 'react'
import CharacterPortrait from '../CharacterPortrait'
import EntityMedallion from '../EntityMedallion'
import ModalDialog from '../ModalDialog'
import { banishmentLabel, isBanished } from '../../utils/banishment'
import '../../styles/world-people.css'

export default function AdventurePeople({ people = [], onDraft }) {
  const [selectedId, setSelectedId] = useState(null)
  // Resolve from the latest public snapshot: a revoked/hidden entity closes immediately.
  const selected = people.find(person => person.id === selectedId)
  if (!people.length) return null
  return <section className="adventure-people" aria-label="已知人物">
    <details><summary>已知人物 <span>{people.length} 位 · 查看立绘与已知信息</span></summary>
      <div className="people-list">{people.map(person => <button type="button" key={person.id}
        className="person-card" onClick={() => setSelectedId(person.id)} aria-label={`查看人物 ${person.name}`}>
        <EntityMedallion entity={person} size="lg" /><span><strong>{person.name}</strong>
          <small>{banishmentLabel(person) || (person.location_name ? `已知地点：${person.location_name}` : '地点未明确')}</small></span>
      </button>)}</div>
    </details>
    {selected && <ModalDialog key={selected.id} label={`人物：${selected.name}`} onClose={() => setSelectedId(null)} className="person-dialog">
      <header><h2>{selected.name}</h2><button type="button" className="btn-ghost" onClick={() => setSelectedId(null)}>关闭</button></header>
      <div className="person-detail"><CharacterPortrait entity={selected} /><div>
        {selected.location_name && <p>已知地点：{selected.location_name}</p>}
        {isBanished(selected) && <p role="status">{banishmentLabel(selected)}，目前无法在此处交谈。已知信息仍然保留。</p>}
        <h3>已经了解到的事</h3>
        {selected.facts?.length ? <ul>{selected.facts.map(fact => <li key={fact.id}>{fact.text}</li>)}</ul>
          : <p>还没有记录更多信息，可以在冒险中继续了解。</p>}
        {onDraft && <button type="button" className="btn-gold" disabled={isBanished(selected)} onClick={() => {
          onDraft(`我想与${selected.name}交谈：`); setSelectedId(null)
        }}>准备交谈内容</button>}
        <p className="appearance-hint">此处记录已知人物；是否在场、能否交谈，以当前场景为准。</p>
      </div></div>
    </ModalDialog>}
  </section>
}
