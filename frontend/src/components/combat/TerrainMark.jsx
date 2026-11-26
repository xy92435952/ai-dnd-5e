export default function TerrainMark({ terrain }) {
  if (!terrain) return null
  const shape = terrain === 'objective'
    ? <><path d="M12 38V20a12 12 0 0 1 24 0v18M8 38h32M20 25h10m-4-4 4 4-4 4" /></>
    : terrain === 'drop'
      ? <path d="M9 10h17v25m-8-8 8 8 8-8M29 41h10" />
    : terrain === 'hazard'
      ? <path d="M24 5c2 12 15 14 13 26-1 9-23 15-27 0-2-8 5-11 7-18 0 8 5 9 5 9s5-5 2-17Zm0 21c-7 9-5 14 1 14s7-6-1-14Z" />
      : ['difficult', 'difficult_terrain'].includes(terrain)
        ? <><path d="m7 30 7-6 9 4-1 9H9Zm21-12 7-3 7 6-3 9-11-2ZM13 9l8 2-1 8-10-1Z" /><path d="m28 36 8 2M5 21l4-2" /></>
        : ['cover', 'half_cover', 'three_quarters_cover'].includes(terrain)
          ? <><path d="M10 14h28v25H10ZM10 14l14 13 14-13M10 39l14-12 14 12M10 14l9-6h25v25l-6 6" /></>
          : <><path d="m5 37 3-21 9-9 15 2 11 13-3 17ZM8 16l15 5 9-12M23 21l-2 17M23 21l20 1" /></>
  return <svg className={`terrain-mark terrain-mark-${terrain}`} viewBox="0 0 48 48" fill="none"
    stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" aria-hidden="true">{shape}</svg>
}
