const MODE_KEY = 'combat_renderer_mode'

function probeContext(canvas, type, options) {
  try {
    return options ? canvas.getContext(type, options) : canvas.getContext(type)
  } catch {
    return null
  }
}

function usesSoftwareRenderer(context) {
  try {
    const info = context.getExtension?.('WEBGL_debug_renderer_info')
    const renderer = context.getParameter?.(info?.UNMASKED_RENDERER_WEBGL ?? context.RENDERER)
    return /SwiftShader|Software|llvmpipe|Basic Render/i.test(renderer)
  } catch {
    return false
  }
}

export function detectWebGlTier(createCanvas) {
  if (!createCanvas && (typeof document === 'undefined' ||
    (!globalThis.WebGLRenderingContext && !globalThis.WebGL2RenderingContext))) return 'none'
  let canvas
  try {
    canvas = createCanvas?.() || document.createElement('canvas')
  } catch {
    return 'none'
  }
  const strict = { failIfMajorPerformanceCaveat: true }
  const hardwareContext = probeContext(canvas, 'webgl2', strict) || probeContext(canvas, 'webgl', strict)
  const context = hardwareContext || probeContext(canvas, 'webgl2') || probeContext(canvas, 'webgl')
  if (!context) return 'none'

  const tier = hardwareContext && !usesSoftwareRenderer(context) ? 'hardware' : 'caveat'
  try {
    context.getExtension?.('WEBGL_lose_context')?.loseContext()
  } catch { /* Releasing the probe is optional on contexts without the extension. */ }
  return tier
}

export function detectWebGlSupport(createCanvas) {
  return detectWebGlTier(createCanvas) !== 'none'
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

const MINIATURE_MODE_KEY = 'combat_miniature_mode'
const miniatureModes = new Set(['hybrid', 'mixed', 'standee'])

export function readCombatMiniatureMode() {
  try {
    const mode = localStorage.getItem(MINIATURE_MODE_KEY)
    if (miniatureModes.has(mode)) return mode
  } catch { /* Browser storage is optional. */ }
  return 'hybrid'
}

export function saveCombatMiniatureMode(mode) {
  if (!miniatureModes.has(mode)) return
  try { localStorage.setItem(MINIATURE_MODE_KEY, mode) }
  catch { /* Keep the session preference in React state. */ }
}
