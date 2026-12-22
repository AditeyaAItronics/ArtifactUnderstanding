import type { DocumentStatus } from '../api/client'

export const STATUS_LABELS: Record<DocumentStatus, string> = {
  pending: 'Waiting',
  analyzing: 'Analyzing…',
  ready: 'Ready',
  failed: 'Failed',
}

export function isProcessing(status: DocumentStatus): boolean {
  return status === 'pending' || status === 'analyzing'
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString()
}

/** "research paper" -> "Research paper" */
export function formatDocType(docType: string): string {
  return docType.charAt(0).toUpperCase() + docType.slice(1)
}

/** "just now", "5 minutes ago", "3 days ago"; older than a month falls back to the date. */
export function formatRelative(iso: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000))
  if (seconds < 60) return 'just now'
  const units: [number, string][] = [
    [60, 'minute'],
    [60, 'hour'],
    [24, 'day'],
  ]
  let value = seconds
  let label = 'second'
  for (const [size, name] of units) {
    if (value < size) break
    value = Math.floor(value / size)
    label = name
  }
  if (label === 'day' && value >= 30) return formatDate(iso)
  return `${value} ${label}${value === 1 ? '' : 's'} ago`
}
