// Files the user attaches. The main process reads them, never the window, and only files the user picked or dropped;
// it uploads each to the core in bounded chunks and gets back a core-owned reference (protocol.md, Attachments).
import { createHash, randomUUID } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { open, stat } from 'node:fs/promises'
import { basename, extname, isAbsolute } from 'node:path'
import type { AttachmentRef, CoreError, LateReceipt, Result, StagedAttachment } from '../shared/api'
import type { Settled } from './broker'

export interface AttachmentLimits {
  attachment_bytes: number
  chunk_bytes: number
}

type Source = { kind: 'path'; path: string } | { kind: 'bytes'; data: Buffer }

interface Entry extends StagedAttachment {
  source: Source
  cancelled: boolean
  uploading: boolean
  waiting?: string
  uploadId?: string
}

export interface Requester {
  request(method: string, params?: Record<string, unknown>, id?: string): Promise<Settled>
  on?(event: 'receipt', listener: (receipt: LateReceipt) => void): unknown
}

const TYPES: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.bmp': 'image/bmp',
  '.svg': 'image/svg+xml',
  '.pdf': 'application/pdf',
  '.txt': 'text/plain',
  '.md': 'text/markdown',
  '.log': 'text/plain',
  '.csv': 'text/csv',
  '.json': 'application/json',
  '.yaml': 'application/yaml',
  '.yml': 'application/yaml',
  '.xml': 'application/xml',
  '.html': 'text/html',
  '.py': 'text/x-python',
  '.js': 'text/javascript',
  '.ts': 'text/plain',
  '.sh': 'text/x-shellscript',
  '.zip': 'application/zip',
  '.gz': 'application/gzip',
  '.tar': 'application/x-tar',
  '.exe': 'application/x-msdownload'
}

export function mimeFor(name: string): string {
  return TYPES[extname(name).toLowerCase()] ?? 'application/octet-stream'
}

function failure(code: string, message: string): { ok: false; error: CoreError } {
  return { ok: false, error: { code, message, disposition: 'not_dispatched' } }
}

/** How many committed uploads are remembered for a removal before Send; the oldest are forgotten first. */
const COMMITTED_KEPT = 2_048

export class AttachmentManager extends EventEmitter {
  private readonly entries = new Map<string, Entry>()
  /** Uploads committed to the core but perhaps never sent, by attachment id: removing one discards it there. */
  private readonly committed = new Map<string, string>()
  private readonly awaiting = new Map<string, (answer: Settled) => void>()
  // A removed recording must not keep its bytes or upload coroutine alive until reconnect.
  private readonly discarded = new Map<string, string | undefined>()

  constructor(
    private readonly core: Requester,
    private readonly limits: () => AttachmentLimits
  ) {
    super()
    core.on?.('receipt', ({ id, settled }) => {
      const resolve = this.awaiting.get(id)
      this.awaiting.delete(id)
      resolve?.(settled)
      if (this.discarded.has(id)) {
        const uploadId = this.discarded.get(id) ?? (settled.ok && (settled.result as { upload_id?: string } | null)?.upload_id)
        this.discarded.delete(id)
        if (uploadId) void this.cancelUpload(uploadId)
      }
    })
  }

  private async cancelUpload(uploadId: string): Promise<void> {
    try { await this.core.request('attachments.cancel', { upload_id: uploadId }) } catch { /* core TTL owns cleanup */ }
  }

  private stopWaiting(entry: Entry): void {
    const id = entry.waiting
    if (!id) return
    const resolve = this.awaiting.get(id)
    if (!resolve) return // the receipt already landed
    this.awaiting.delete(id)
    this.discarded.set(id, entry.uploadId)
    delete entry.uploadId // cleanup now belongs to the late receipt, not the disconnected link
    resolve(failure('cancelled', 'Attachment cancelled.'))
  }

  /** A recording has no file to pick again. Keep its upload pending while the Broker reconciles the exact
   * command, including a receipt that beats the continuation of request(). Never abandon a missing commit. */
  private async step(entry: Entry, method: string, params: Record<string, unknown>): Promise<{ answer: Settled; late: boolean }> {
    if (entry.source.kind !== 'bytes' || entry.mime !== 'audio/webm' || !this.core.on) {
      return { answer: await this.core.request(method, params), late: false }
    }
    const id = randomUUID()
    const receipt = new Promise<Settled>((resolve) => this.awaiting.set(id, resolve))
    try {
      const answer = await this.core.request(method, params, id)
      if (answer.ok || answer.error.code !== 'no_receipt') return { answer, late: false }
      entry.waiting = id
      if (entry.cancelled) this.stopWaiting(entry)
      return { answer: await receipt, late: true }
    } finally {
      delete entry.waiting
      this.awaiting.delete(id)
    }
  }

  /** A file the user picked or dropped. Only an absolute path to a regular file within the size limit is accepted. */
  async stagePath(path: string): Promise<Result<StagedAttachment>> {
    if (typeof path !== 'string' || !path || !isAbsolute(path)) return failure('bad_request', 'That file has no usable path.')
    let info
    try {
      info = await stat(path)
    } catch {
      return failure('not_found', `Can't read ${basename(path)}.`)
    }
    if (!info.isFile()) return failure('unsupported_type', `${basename(path)} isn't a regular file.`)
    const name = basename(path)
    return this.stage({ kind: 'path', path }, name, mimeFor(name), info.size)
  }

  /** Bytes the window already holds, such as a pasted image. */
  stageBytes(name: string, mime: string, data: Buffer): Result<StagedAttachment> {
    return this.stage({ kind: 'bytes', data }, name || 'pasted', mime || mimeFor(name), data.length)
  }

  private stage(source: Source, name: string, mime: string, size: number): Result<StagedAttachment> {
    if (size < 0) return failure('bad_request', `${name} has no size.`) // empty files are fine, as in Odin
    const limit = this.limits().attachment_bytes
    if (size > limit) return failure('too_large', `${name} is larger than the ${Math.round(limit / (1024 * 1024))} MiB limit.`)
    const entry: Entry = { id: randomUUID(), name, mime, size, source, cancelled: false, uploading: false }
    this.entries.set(entry.id, entry)
    return { ok: true, result: { id: entry.id, name, mime, size } }
  }

  /** Uploads a staged attachment and returns the core's reference. Progress is emitted as 'progress'. */
  async upload(id: string, conversationId: string): Promise<Result<AttachmentRef>> {
    const entry = this.entries.get(id)
    if (!entry) return failure('not_found', 'That attachment is gone; attach it again.')
    if (entry.uploading) return failure('busy', 'That attachment is already uploading.')
    entry.uploading = true
    try {
      const binding = {
        client_attachment_id: entry.id,
        conversation_id: conversationId,
        name: entry.name,
        size: entry.size,
        mime: entry.mime
      }
      const { answer: begun, late: lateBegin } = await this.step(entry, 'attachments.begin', binding)
      // A pruned begin receipt cannot hide a commit: we never got as far as sending the first byte.
      if (!begun.ok) return this.drop(id, lateBegin && begun.error.code === 'receipt_expired'
        ? failure('expired', 'The upload expired before it could start.') : begun)
      const { upload_id: uploadId, chunk_bytes: offered } = begun.result as { upload_id: string; chunk_bytes: number }
      entry.uploadId = uploadId
      // From here on, any way out other than a commit cancels the upload in the core.
      const abandon = async <T>(result: Result<T>): Promise<Result<T>> => {
        if (entry.uploadId) await this.cancelUpload(entry.uploadId)
        return this.drop(id, result)
      }
      const chunkBytes = Math.max(1, Math.min(offered || this.limits().chunk_bytes, this.limits().chunk_bytes))
      const digest = createHash('sha256')
      let offset = 0
      try {
        for await (const chunk of this.chunks(entry, chunkBytes)) {
          if (entry.cancelled) return abandon(failure('cancelled', 'Attachment cancelled.'))
          digest.update(chunk)
          const { answer: sent } = await this.step(entry, 'attachments.chunk', { upload_id: uploadId, offset, data_b64: chunk.toString('base64') })
          if (!sent.ok) return abandon(sent)
          offset += chunk.length
          this.emit('progress', { id, sent: offset, size: entry.size })
        }
      } catch {
        return abandon(failure('internal', `Couldn't read ${entry.name}.`))
      }
      if (offset !== entry.size) return abandon(failure('bad_request', `${entry.name} changed while it was being attached.`))
      // A cancel that came during the last chunk still wins: nothing is committed after it.
      if (entry.cancelled) return abandon(failure('cancelled', 'Attachment cancelled.'))
      const { answer: committed, late } = await this.step(entry, 'attachments.commit', { upload_id: uploadId, sha256: digest.digest('hex') })
      if (!committed.ok && !(late && committed.error.code === 'receipt_expired')) return abandon(committed)
      // A journaled success can outlive cancellation, expiry or conversation deletion. A fresh begin with
      // the same client identity checks the current upload, without sending bytes or committing again.
      // If that answer was also replayed, it isn't current either.
      if (late) {
        while (!entry.cancelled) {
          const active = await this.step(entry, 'attachments.begin', binding)
          if (active.late && !active.answer.ok && active.answer.error.code === 'receipt_expired') continue
          if (!active.answer.ok) return abandon(active.answer)
          if ((active.answer.result as { upload_id: string }).upload_id !== uploadId) {
            return abandon(failure('expired', 'The original upload is no longer available.'))
          }
          if (!active.late) break
        }
      }
      // Removed while the commit was on its way: the committed upload is discarded too.
      if (entry.cancelled) return abandon(failure('cancelled', 'Attachment cancelled.'))
      if (!committed.ok) return abandon(committed)
      this.entries.delete(id)
      this.committed.set(id, uploadId)
      for (const oldest of this.committed.keys()) {
        if (this.committed.size <= COMMITTED_KEPT) break
        this.committed.delete(oldest)
      }
      return { ok: true, result: (committed.result as { attachment: AttachmentRef }).attachment }
    } catch {
      if (entry.uploadId) await this.cancelUpload(entry.uploadId)
      return this.drop(id, failure('internal', `Couldn't attach ${entry.name}.`))
    } finally {
      entry.uploading = false
    }
  }

  /** Forgets a staged attachment, including any bytes it holds, and passes the failure on. */
  private drop<T>(id: string, result: Result<T>): Result<T> {
    this.entries.delete(id)
    return result
  }

  /**
   * Stops an upload between chunks, drops an attachment that hasn't started, or discards a committed upload that was
   * never sent (the core refuses to discard one a message has taken, so a late call cannot remove a sent attachment).
   */
  async cancel(id: string): Promise<void> {
    const entry = this.entries.get(id)
    if (entry) {
      if (entry.uploading) {
        entry.cancelled = true
        this.stopWaiting(entry)
      } else this.entries.delete(id)
      return
    }
    const uploadId = this.committed.get(id)
    if (uploadId === undefined) return
    this.committed.delete(id)
    // Best-effort, as any cancel: an unreachable core expires an upload that was never sent.
    await this.cancelUpload(uploadId)
  }

  private async *chunks(entry: Entry, size: number): AsyncGenerator<Buffer> {
    if (entry.source.kind === 'bytes') {
      for (let at = 0; at < entry.source.data.length; at += size) yield entry.source.data.subarray(at, at + size)
      return
    }
    const handle = await open(entry.source.path, 'r')
    try {
      for (;;) {
        const buffer = Buffer.alloc(size)
        const { bytesRead } = await handle.read(buffer, 0, size, null)
        if (bytesRead === 0) return
        yield buffer.subarray(0, bytesRead)
      }
    } finally {
      await handle.close()
    }
  }
}
