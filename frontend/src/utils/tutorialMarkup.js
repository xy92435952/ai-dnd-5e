import { createElement, Fragment } from 'react'

const TUTORIAL_ALLOWED_MARKUP_CLASSES = new Set(['coach-highlight', 'coach-key'])

function renderTutorialMarkupNodes(nodes, keyPrefix = 'tutorial-markup') {
  return Array.from(nodes).map((node, index) => {
    const key = `${keyPrefix}-${index}`
    if (node.nodeType === 3) return node.textContent
    if (node.nodeType !== 1) return null

    const tag = node.tagName.toLowerCase()
    if (tag === 'script' || tag === 'style') return null
    if (tag === 'br') return createElement('br', { key })

    const children = renderTutorialMarkupNodes(node.childNodes, key)
    if (tag === 'span') {
      const className = Array.from(node.classList).find(item => (
        TUTORIAL_ALLOWED_MARKUP_CLASSES.has(item)
      ))
      return className
        ? createElement('span', { key, className }, children)
        : createElement(Fragment, { key }, children)
    }
    if (tag === 'i' || tag === 'em') return createElement('i', { key }, children)
    return createElement(Fragment, { key }, children)
  })
}

export function renderTutorialMarkup(markup) {
  if (!markup) return null
  const text = String(markup)
  if (!text.includes('<')) return text
  if (typeof DOMParser === 'undefined') {
    return text
      .replace(/<br\s*\/?>/gi, '\n')
      .replace(/<[^>]*>/g, '')
  }

  const doc = new DOMParser().parseFromString(text, 'text/html')
  return renderTutorialMarkupNodes(doc.body.childNodes)
}
