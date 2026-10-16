/**
 * juice.js — 游戏感反馈工具库
 * =================================
 * 源自 design bundle (chat1.md 最后阶段)，移植到当前 React 项目。
 * 故意不包含 3D 骰子组件（我们已有 DiceRollerOverlay / FantasticDice），
 * 但保留骰子音效 JuiceAudio.dice() 可供现有骰子系统调用。
 *
 * 功能：
 *   1) JuiceAudio — 兼容接口；采样/合成音效与 BGM 共用 audio/gameAudio 设置
 *   2) shake(el, intensity, duration) — 震屏
 *   3) flash(el, color, duration) — 闪白
 *   4) useCountUp(target, duration) — 数字滚动 hook
 *   5) useFloaters() — 浮字列表 hook
 *
 * 使用方式：
 *   import { JuiceAudio, shake, flash, useCountUp, useFloaters } from '@/juice'
 *   JuiceAudio.crit()
 *   shake(document.querySelector('.combat-grid'))
 *   const hp = useCountUp(character.hp_current)
 */

import { useEffect, useRef, useState } from 'react'

// Existing callers share persisted volume/mute with music and sampled effects.
import { gameAudio } from './audio/gameAudio'
const JuiceAudio = {
  mute: (muted = true) => gameAudio.configure({ muted }),
  isMuted: () => gameAudio.getSnapshot().muted,
  ...Object.fromEntries(['hover', 'click', 'select', 'dice', 'crit', 'hit', 'miss', 'heal', 'spell', 'turn', 'page', 'unlock']
    .map(name => [name, options => gameAudio.play(name, options)])),
}

// 挂到 window 方便在非 React 场景（如 DiceRollerOverlay 内部）直接调用
if (typeof window !== 'undefined') {
  window.JuiceAudio = JuiceAudio
}

// ── 2. 震屏 & 闪白 ────────────────────────────────────────
function shake(el, intensity = 8, duration = 380) {
  if (!el) return
  el.style.setProperty('--shake-x', intensity + 'px')
  el.classList.remove('jc-shake')
  // force reflow
  void el.offsetWidth
  el.classList.add('jc-shake')
  setTimeout(() => el.classList.remove('jc-shake'), duration)
}

function flash(el, color = 'rgba(255,240,200,.6)', duration = 260) {
  if (!el) return
  const f = document.createElement('div')
  f.className = 'jc-flash'
  f.style.setProperty('--jc-flash-color', color)
  f.style.setProperty('--jc-flash-duration', `${duration}ms`)
  const prev = getComputedStyle(el).position
  if (prev === 'static') el.style.position = 'relative'
  el.appendChild(f)
  setTimeout(() => f.remove(), duration + 20)
}

// 也挂 window 方便 imperative 调用
if (typeof window !== 'undefined') {
  window.JuiceShake = shake
  window.JuiceFlash = flash
}

// ── 3. useCountUp — 数字滚动 hook ─────────────────────────
function useCountUp(target, duration = 600) {
  const [val, setVal] = useState(target)
  const prevTarget = useRef(target)
  useEffect(() => {
    if (prevTarget.current === target) return
    const from = prevTarget.current
    const to = target
    prevTarget.current = target
    const start = performance.now()
    let raf
    const tick = (now) => {
      const t = Math.min(1, (now - start) / duration)
      const eased = 1 - Math.pow(1 - t, 3) // easeOutCubic
      setVal(Math.round(from + (to - from) * eased))
      if (t < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target, duration])
  return val
}

// ── 4. 浮字管理 hook ──────────────────────────────────────
// 使用方式：
//   const [floaters, spawnFloater] = useFloaters()
//   spawnFloater({ text: '-12', kind: 'dmg', x: 140, y: 80 })
//   return <>{floaters.map(f => <div key={f.id} className={`jc-floater ${f.kind}`}
//                                        style={{left: f.x, top: f.y}}>{f.text}</div>)}</>
function useFloaters() {
  const [items, setItems] = useState([])
  const spawn = (opts) => {
    const id = Math.random().toString(36).slice(2)
    const dur = opts.kind === 'crit' ? 1600 : 1400
    setItems(prev => [...prev, { id, ...opts }])
    setTimeout(() => setItems(prev => prev.filter(x => x.id !== id)), dur)
  }
  return [items, spawn]
}

export { JuiceAudio, shake, flash, useCountUp, useFloaters }
