import { describe, expect, it, vi } from 'vitest'
import { sideChatSchema } from '../src/main/schemas'
import { Broker } from '../src/main/broker'

describe('isolated side requests', () => {
  it('only admits scoped questions and revisioned thread controls', () => {
    const valid = (payload: object) => sideChatSchema.safeParse({ conversation_id: 'parent', ...payload }).success
    expect(valid({ action: 'list' })).toBe(true)
    expect(valid({ action: 'ask', text: 'question' })).toBe(true)
    for (const action of ['refresh', 'summarize']) expect(valid({ action, id: 'one', revision: 1 })).toBe(false)
    for (const action of ['stop', 'dismiss']) {
      expect(valid({ action, id: 'one', revision: 1 })).toBe(true)
      expect(valid({ action, id: 'one' })).toBe(false)
      expect(valid({ action, id: 'one', revision: 1, text: 'extra' })).toBe(false)
    }
    for (const text of ['', ' ', 'x'.repeat(16001)]) expect(valid({ action: 'ask', text })).toBe(false)
    for (const extra of [{ model: 'new' }, { system: 'new' }, { tools: [] }, { id: 'one' }, { revision: 1 }]) {
      expect(valid({ action: 'ask', text: 'hello', ...extra })).toBe(false)
    }
  })

  it('a lost side admission is never replayed on reconnect', async () => {
    const broker = new Broker({ profileId: 'test', socketPath: '', readToken: () => '', clientVersion: 'test', sealed: false })
    Object.assign(broker, { link: 'ready', socket: { write: vi.fn(), destroy: vi.fn() } })
    const pending = broker.request('side.chat', { action: 'ask', conversation_id: 'c1', text: 'private' })
    broker.close()
    expect(await pending).toMatchObject({ ok: false, error: { code: 'no_receipt' } })
    expect(broker.unreceiptedCount).toBe(0)
  })
})
