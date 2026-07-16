import { afterEach, describe, expect, it } from 'vitest'
import { getTutorialProgress } from '../tutorialProgress'

describe('getTutorialProgress', () => {
  afterEach(() => localStorage.removeItem('tutorial_progress'))

  it('counts saved chapters and tolerates malformed storage', () => {
    localStorage.setItem('tutorial_progress', JSON.stringify({ intro: 'done', create: 'done' }))
    expect(getTutorialProgress()).toBe(2)

    localStorage.setItem('tutorial_progress', '{bad json')
    expect(getTutorialProgress()).toBe(0)
  })
})
