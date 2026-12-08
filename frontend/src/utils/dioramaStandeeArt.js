import * as THREE from 'three'
import { charactersApi } from '../api/client'
import { moduleArtApi } from '../api/moduleArt'

function rounded(ctx, x, y, w, h, radius) {
  if (ctx.roundRect) ctx.roundRect(x, y, w, h, radius)
  else ctx.rect(x, y, w, h)
}

function paintTexture(document, width, height, paint) {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const context = canvas.getContext('2d')
  if (context) paint(context, width, height)
  const texture = new THREE.CanvasTexture(canvas)
  texture.encoding = THREE.sRGBEncoding
  return texture
}

export function standeeEmblemTexture(document, unit, accent) {
  return paintTexture(document, 256, 384, (ctx, width, height) => {
    const stone = ctx.createLinearGradient(24, 0, width, height)
    stone.addColorStop(0, unit.side === 'enemy' ? '#542425' : '#34424c')
    stone.addColorStop(.56, '#171b22')
    stone.addColorStop(1, '#08090c')
    ctx.beginPath()
    rounded(ctx, 7, 7, width - 14, height - 14, 17)
    ctx.fillStyle = stone
    ctx.fill()
    ctx.strokeStyle = accent
    ctx.lineWidth = 3
    ctx.stroke()
    ctx.beginPath()
    rounded(ctx, 17, 17, width - 34, height - 34, 11)
    ctx.strokeStyle = '#987953'
    ctx.lineWidth = 1
    ctx.stroke()
    ctx.save()
    ctx.translate(width / 2, 175)
    for (let tick = 0; tick < 24; tick++) {
      ctx.rotate(Math.PI / 12)
      ctx.strokeStyle = tick % 6 ? '#7c674e' : accent
      ctx.lineWidth = tick % 6 ? 2 : 4
      ctx.beginPath()
      ctx.moveTo(0, 78)
      ctx.lineTo(0, tick % 6 ? 85 : 98)
      ctx.stroke()
    }
    ctx.strokeStyle = accent
    ctx.lineWidth = 2
    ctx.beginPath()
    ctx.moveTo(0, -67)
    ctx.lineTo(56, -37)
    ctx.lineTo(47, 38)
    ctx.lineTo(0, 68)
    ctx.lineTo(-47, 38)
    ctx.lineTo(-56, -37)
    ctx.closePath()
    ctx.stroke()
    ctx.fillStyle = '#fae7c0'
    ctx.font = 'bold 57px Georgia, serif'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText(Array.from(unit.name)[0] || '◇', 0, 2)
    ctx.restore()
    ctx.fillStyle = '#bfa57d'
    ctx.textAlign = 'center'
    ctx.font = '17px system-ui, sans-serif'
    ctx.fillText(unit.name, width / 2, 306, width - 52)
  })
}

export function standeeLabelTexture(document, label, accent) {
  return paintTexture(document, 192, 56, (ctx, width, height) => {
    ctx.beginPath()
    rounded(ctx, 4, 4, width - 8, height - 8, 12)
    ctx.fillStyle = '#100d10'
    ctx.fill()
    ctx.strokeStyle = accent
    ctx.lineWidth = 3
    ctx.stroke()
    ctx.fillStyle = '#f3e0be'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.font = 'bold 28px system-ui, sans-serif'
    ctx.fillText(label, width / 2, height / 2 + 1, width - 24)
  })
}

function readImage(document, url, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) throw signal.reason
    const image = document.createElement('img')
    const finish = (callback, value) => {
      signal.removeEventListener('abort', abort)
      image.onload = null
      image.onerror = null
      callback(value)
    }
    const abort = () => {
      finish(reject, signal.reason)
      image.removeAttribute('src')
    }
    signal.addEventListener('abort', abort, { once: true })
    image.onload = () => finish(resolve, image)
    image.onerror = () => finish(reject, new Error('Portrait could not be decoded'))
    image.src = url
  })
}

export async function loadStandeePortrait(document, art, signal) {
  let objectUrl
  try {
    if (art.kind === 'upload' || art.kind === 'module') {
      const blob = art.kind === 'upload' ? await charactersApi.portraitBlob(art.assetId, signal)
        : await moduleArtApi.image(art.assetId, art.sessionId, signal)
      if (signal.aborted) throw signal.reason
      objectUrl = URL.createObjectURL(blob)
    }
    const image = await readImage(document, art.url || objectUrl, signal)
    return paintTexture(document, 256, 384, (ctx, width, height) => {
      const zoom = THREE.MathUtils.clamp(art.crop.zoom ?? 1.8, 1, 3)
      const aspect = width / height
      const frameWidth = Math.min(image.naturalWidth, image.naturalHeight * aspect) / zoom
      const frameHeight = frameWidth / aspect
      const x = (image.naturalWidth - frameWidth) * THREE.MathUtils.clamp(art.crop.x ?? .5, 0, 1)
      const y = (image.naturalHeight - frameHeight) * THREE.MathUtils.clamp(art.crop.y ?? 0, 0, 1)
      ctx.beginPath()
      rounded(ctx, 0, 0, width, height, 12)
      ctx.clip()
      ctx.drawImage(image, x, y, frameWidth, frameHeight, 0, 0, width, height)
    })
  } finally {
    if (objectUrl) URL.revokeObjectURL(objectUrl)
  }
}
