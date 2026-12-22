import { describe, expect, it } from 'vitest'
import { formatRelative } from './format'

const NOW = new Date('2026-12-21T12:00:00Z').getTime()
const ago = (ms: number) => new Date(NOW - ms).toISOString()

describe('formatRelative', () => {
  it.each([
    [10_000, 'just now'],
    [60_000, '1 minute ago'],
    [5 * 60_000, '5 minutes ago'],
    [3_600_000, '1 hour ago'],
    [3 * 3_600_000, '3 hours ago'],
    [86_400_000, '1 day ago'],
    [2 * 86_400_000, '2 days ago'],
  ])('%i ms ago reads "%s"', (elapsed, expected) => {
    expect(formatRelative(ago(elapsed), NOW)).toBe(expected)
  })

  it('uses the date once it is a month old, and never goes negative', () => {
    expect(formatRelative(ago(45 * 86_400_000), NOW)).toBe(new Date(ago(45 * 86_400_000)).toLocaleDateString())
    expect(formatRelative(new Date(NOW + 60_000).toISOString(), NOW)).toBe('just now')
  })
})
