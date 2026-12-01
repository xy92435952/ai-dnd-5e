export default function ClericDomainSpells({ spells }) {
  if (!spells.length) return null

  return (
    <div>
      <strong>领域常备法术</strong>
      <ul aria-label="领域常备法术">
        {spells.map(spell => (
          <li key={spell.name_en || spell.name}>
            {spell.name}{spell.catalogued === false && '（暂未收录）'}
          </li>
        ))}
      </ul>
    </div>
  )
}
