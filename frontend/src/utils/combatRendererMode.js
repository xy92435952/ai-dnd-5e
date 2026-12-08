const MODE_KEY = 'combat_renderer_mode'

export function detectWebGlSupport(createCanvas) {
  if (!createCanvas && typeof document === 'undefined') return false
  if (!createCanvas && !globalThis.WebGLRenderingContext && !globalThis.WebGL2RenderingContext) return false
  try {
    const canvas = createCanvas?.() || document.createElement('canvas')
    const options = { failIfMajorPerformanceCaveat: true }
    const context = canvas.getContext('webgl2', options) || canvas.getContext('webgl', options)
    if (!context) return false
    context.getExtension?.('WEBGL_lose_context')?.loseContext()
    return true
  } catch {
    return false
  }
}

export function readCombatRendererMode(canRenderDiorama) {
  if (!canRenderDiorama) return 'grid'
  try { return localStorage.getItem(MODE_KEY) === 'grid' ? 'grid' : 'diorama' }
  catch { return 'diorama' }
}

export function saveCombatRendererMode(mode) {
  try { localStorage.setItem(MODE_KEY, mode) }
  catch { /* The renderer still works with storage disabled. */ }
}
