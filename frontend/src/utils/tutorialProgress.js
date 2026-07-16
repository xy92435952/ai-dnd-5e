export function getTutorialProgress() {
  try {
    const raw = JSON.parse(localStorage.getItem('tutorial_progress') || '{}')
    return Object.keys(raw).length
  } catch {
    return 0
  }
}
