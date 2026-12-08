import { downloadBlob, filenameStem } from './downloadBlob'

export const CHRONICLE_STATS = [
  ['nat20_count', '天然 20'], ['nat1_count', '天然 1'], ['whispers_revealed', '公开低语'],
  ['props_triggered', '物件触发'], ['enemies_subdued', '制服敌人'],
]
export const CHRONICLE_HIGHLIGHTS = {
  nat20: '天然 20', nat1: '天然 1', whisper: '技能低语', prop: '环境奇袭',
  parley: '战中劝降', capture: '非致命击倒', milestone: '里程碑',
}
export const highlightLabel = entry => CHRONICLE_HIGHLIGHTS[entry.kind] + (entry.private ? ' · 私密' : '')

const INK = '#f4e4c8'
const GOLD = '#edbd72'
const MUTED = '#d4bb96'
const WIDTH = 840
const MARGIN = 56
const FONT = '"Noto Serif SC", "Songti SC", SimSun, serif'

function wrap(ctx, text, width) {
  const lines = []
  for (const paragraph of String(text ?? '').split('\n')) {
    let line = ''
    const words = paragraph.match(/[A-Za-z0-9]+[ _-]?|./gu) || []
    for (const word of words.flatMap(word => ctx.measureText(word).width > width ? Array.from(word) : [word])) {
      if (line && ctx.measureText(line + word).width > width) {
        lines.push(line.trimEnd())
        line = ''
      }
      line += word
    }
    lines.push(line.trimEnd())
  }
  return lines
}

export function drawChroniclePoster(canvas, chronicle) {
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('此设备暂时无法绘制画报。')
  const { header, stats, highlights, party_honors: honors } = chronicle
  const draw = []
  let y = 86
  const width = WIDTH - MARGIN * 2

  function text(value, { size = 20, color = INK, x = MARGIN, maxWidth = width, bold = false } = {}) {
    const font = `${bold ? '700' : '400'} ${size}px ${FONT}`
    ctx.font = font
    for (const line of wrap(ctx, value, maxWidth)) {
      const top = y
      draw.push(() => {
        ctx.font = font
        ctx.fillStyle = color
        ctx.fillText(line, x, top)
      })
      y += size * 1.48
    }
  }

  function rule() {
    const top = y + 8
    draw.push(() => {
      ctx.strokeStyle = '#896337'
      ctx.beginPath()
      ctx.moveTo(MARGIN, top)
      ctx.lineTo(WIDTH - MARGIN, top)
      ctx.stroke()
    })
    y += 30
  }

  text('✦  冒险编年史', { size: 22, color: GOLD })
  text(header.module_name, { size: 41, bold: true })
  text(`${header.campaign_status}  ·  ${header.elapsed_minutes} 分钟  ·  ${header.total_logs} 条纪事`,
    { color: MUTED })
  rule()
  const badges = [...CHRONICLE_STATS.map(([key, name]) => [name, stats[key]]),
    ['战斗胜利', header.combat_victories]]
  const badgeTop = y
  badges.forEach(([label, value], index) => {
    const x = MARGIN + index * width / badges.length
    y = badgeTop
    text(value, { x, size: 27, color: GOLD, bold: true })
    text(label, { x, size: 17, color: MUTED })
  })
  y = badgeTop + 76
  rule()
  text('高光时刻', { size: 28, color: GOLD, bold: true })
  if (!highlights.length) text('暂无可展示的高光时刻。', { color: MUTED })
  for (const entry of highlights) {
    text(highlightLabel(entry), { size: 17, color: GOLD })
    text(entry.text)
    y += 10
  }
  rule()
  text('队伍荣誉', { size: 28, color: GOLD, bold: true })
  for (const honor of honors) {
    text(`◇ ${honor.name} · ${honor.race} ${honor.char_class} · Lv ${honor.level}`, { bold: true })
    text(`${honor.suggested_title} · ${honor.suggested_scar}`, { color: MUTED })
    y += 10
  }

  const height = Math.ceil(y + 48)
  canvas.width = WIDTH * 2
  canvas.height = height * 2
  ctx.scale(2, 2)
  const parchment = ctx.createLinearGradient(0, 0, WIDTH, height)
  parchment.addColorStop(0, '#342218')
  parchment.addColorStop(.48, '#20130f')
  parchment.addColorStop(1, '#301b13')
  ctx.fillStyle = parchment
  ctx.fillRect(0, 0, WIDTH, height)
  ctx.strokeStyle = '#bc9055'
  ctx.strokeRect(22, 22, WIDTH - 44, height - 44)
  ctx.strokeStyle = '#694927'
  ctx.strokeRect(29, 29, WIDTH - 58, height - 58)
  ctx.textBaseline = 'top'
  ctx.font = `22px ${FONT}`
  ctx.fillStyle = GOLD
  for (const [x, top] of [[26, 23], [WIDTH - 46, 23], [26, height - 44], [WIDTH - 46, height - 44]]) {
    ctx.fillText('✦', x, top)
  }
  for (const paint of draw) paint()
}

export async function exportChroniclePng(chronicle) {
  await document.fonts?.ready
  const canvas = document.createElement('canvas')
  drawChroniclePoster(canvas, chronicle)
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'))
  if (!blob) throw new Error('画报 PNG 生成失败。')
  downloadBlob(blob, `${filenameStem(chronicle.header.module_name, 'chronicle')}-编年史.png`)
}
