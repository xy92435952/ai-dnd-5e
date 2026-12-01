export default function GrantedSubclassSpells({ spells, label = '领域常备法术' }) {
  if (!spells.length) return null

  return (
    <div>
      <strong>{label}</strong>
      <ul aria-label={label}>
        {spells.map(spell => (
          <li key={spell.name_en || spell.name}>
            {spell.name}{spell.catalogued === false && '（暂未收录）'}
          </li>
        ))}
      </ul>
    </div>
  )
}
