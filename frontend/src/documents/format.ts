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
