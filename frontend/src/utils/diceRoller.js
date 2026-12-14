import { useGameStore } from '../store/gameStore'

let diceBoxInstance = null
let initPromise = null
let pendingRollResolve = null
let pendingRollConfig = null

export function clearDiceBox() {
  if (!diceBoxInstance) return
  try { diceBoxInstance.clear() } catch {}
}

if (import.meta.hot) {
  import.meta.hot.dispose(() => {
    clearDiceBox()
    diceBoxInstance = null
    initPromise = null
  })
}

async function ensureDiceBox() {
  if (diceBoxInstance) {
    const container = document.getElementById('dice-roller-persistent')
    if (container && diceBoxInstance.canvas && !container.contains(diceBoxInstance.canvas)) {
      container.append(diceBoxInstance.canvas)
      diceBoxInstance.resizeWorld?.()
    }
    return diceBoxInstance
  }
  if (initPromise) return initPromise

  initPromise = (async () => {
    try {
      const mod = await import('@3d-dice/dice-box')
      const DiceBox = mod.default || mod

      const box = new DiceBox({
        container: '#dice-roller-persistent',
        offscreen: false, // server-confirmed d20s must orient before the final frame
        assetPath: '/assets/',
        theme: 'default',
        scale: 6,
        gravity: 1.2,
        mass: 1,
        friction: 0.5,
        restitution: 0.3,
        settleTimeout: 5000,
        spinForce: 6,
        throwForce: 5,
        delay: 10,
        enableShadows: true,
        lightIntensity: 1,
        onRollComplete: (results) => {
          if (box._onSettled) box._onSettled(results)
        },
      })

      await box.init()
      diceBoxInstance = box
      return box
    } catch (err) {
      console.warn('DiceBox init failed:', err)
      initPromise = null
      return null
    }
  })()

  return initPromise
}

export function animateServerDice(roll) {
  let cancelled = false
  let playback
  async function play() {
    if (!window.WebGLRenderingContext && !window.WebGL2RenderingContext) return
    const values = [roll.result, roll.otherRoll].filter(n => Number.isInteger(n) && n >= 1 && n <= 20)
    if (!values.length) return
    const [box, { default: World }, { playTableDice }] = await Promise.all([
      ensureDiceBox(), import('@3d-dice/dice-box/dist/world.onscreen.js'), import('./tableDicePhysics'),
    ])
    if (!box || cancelled) return
    box.clear()
    playback = playTableDice(box, World, values)
    await playback?.completion
  }
  play().catch(() => { if (!cancelled) clearDiceBox() })
  return () => {
    cancelled = true
    playback?.release()
    if (playback) clearDiceBox()
  }
}

export function normalizeDiceRollResult(results, faces = 20, count = 1) {
  const diceCount = Math.max(1, Math.min(Number(count) || 1, 10))
  const dieFaces = Math.max(1, Number(faces) || 20)
  const rolls = []

  for (const group of Array.isArray(results) ? results : []) {
    const childRolls = extractRollValues(group?.rollsArray)
    if (childRolls.length) {
      rolls.push(...childRolls)
      continue
    }

    const nestedRolls = extractRollValues(group?.rolls)
    if (nestedRolls.length) {
      rolls.push(...nestedRolls)
      continue
    }

    if (group?.value != null) {
      const value = Number(group.value)
      if (Number.isFinite(value)) rolls.push(value)
    }
  }

  while (rolls.length < diceCount) {
    rolls.push(Math.floor(Math.random() * dieFaces) + 1)
  }

  const boundedRolls = rolls
    .slice(0, diceCount)
    .map(value => Math.max(1, Math.min(dieFaces, Math.floor(Number(value) || 1))))
  return {
    total: boundedRolls.reduce((sum, value) => sum + value, 0),
    rolls: boundedRolls,
  }
}

function extractRollValues(value) {
  const items = Array.isArray(value)
    ? value
    : value && typeof value === 'object'
      ? Object.values(value)
      : []
  return items
    .map(item => Number(item?.value ?? item?.roll ?? item))
    .filter(number => Number.isFinite(number))
}

export async function rollDice3D(faces = 20, count = 1) {
  await ensureDiceBox()

  return new Promise((resolve) => {
    pendingRollConfig = { faces, count }
    pendingRollResolve = resolve
    useGameStore.getState().showDicePrompt({ faces, count })
  })
}

async function executeRoll(faces, count) {
  try { window.JuiceAudio?.dice?.() } catch (e) {}

  const box = diceBoxInstance
  if (!box) {
    const rolls = Array.from({ length: count }, () => Math.floor(Math.random() * faces) + 1)
    return { total: rolls.reduce((a, b) => a + b, 0), rolls }
  }

  try {
    box.clear()
    if (box.canvas) box.canvas.style.visibility = ''
    const diceCount = Math.max(1, Math.min(count, 10))
    const rollPromise = new Promise(resolve => {
      box._onSettled = (results) => {
        resolve(normalizeDiceRollResult(results, faces, diceCount))
      }
      setTimeout(() => {
        resolve(normalizeDiceRollResult(null, faces, diceCount))
      }, 8000)
    })

    await box.roll(`${diceCount}d${faces}`)
    return await rollPromise
  } catch (err) {
    console.warn('Roll error:', err)
    try { box.clear() } catch (_) {}
    const rolls = Array.from({ length: count }, () => Math.floor(Math.random() * faces) + 1)
    return { total: rolls.reduce((a, b) => a + b, 0), rolls }
  }
}

export function getPendingRollConfig(fallback = null) {
  return pendingRollConfig || fallback
}

export async function completePendingDiceRoll(config) {
  if (!config) return null
  const result = await executeRoll(config.faces, config.count || 1)
  const resolve = pendingRollResolve
  pendingRollResolve = null
  pendingRollConfig = null
  resolve?.(result)
  return result
}
