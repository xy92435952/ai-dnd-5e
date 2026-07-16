import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { renderTutorialMarkup } from '../tutorialMarkup'

describe('renderTutorialMarkup', () => {
  it('keeps allowlisted markup and removes executable markup', () => {
    const { container } = render(
      <div>
        {renderTutorialMarkup(
          'Use <span class="coach-highlight">cover</span><br/><script>bad()</script>',
        )}
      </div>,
    )

    expect(container.querySelector('.coach-highlight')).toHaveTextContent('cover')
    expect(container.querySelectorAll('br')).toHaveLength(1)
    expect(container).not.toHaveTextContent('bad()')
  })
})
