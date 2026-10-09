/** Use only entities already projected to this player; never consult module data. */
export function publicSpeaker(segment, people = [], companions = []) {
  const candidates = segment?.role === 'npc' ? people : segment?.role === 'companion' ? companions : []
  if (segment?.speaker_id) return candidates.find(person => person.id === segment.speaker_id) || null
  const matches = candidates.filter(person => person.name === segment?.speaker)
  return matches.length === 1 ? matches[0] : null
}
