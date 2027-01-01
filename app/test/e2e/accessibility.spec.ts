import { test, expect, _electron as electron, type ElectronApplication, type Page, type Locator } from '@playwright/test'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readlinkSync, rmSync, writeFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import { basename, dirname, join, resolve } from 'node:path'

const appDir = resolve(__dirname, '../..')
// A source-tree engine reports the product version from app/package.json, as /status shows it.
const appVersion = (JSON.parse(readFileSync(join(appDir, 'package.json'), 'utf8')) as { version: string }).version
const axePath = require.resolve('axe-core/axe.min.js')
let app: ElectronApplication
let page: Page
let root: string
let launchEvidence: unknown

test.beforeEach(async () => {
  // Fail closed even when somebody calls the Playwright CLI directly.
  expect(process.env.ODIN_REAL_CORE_OUTER_PID_NS).toBeTruthy()
  expect(readlinkSync('/proc/self/ns/pid')).not.toBe(process.env.ODIN_REAL_CORE_OUTER_PID_NS)
  const init = readFileSync('/proc/1/cmdline', 'utf8').split('\0')
  expect(init).toContain(join(appDir, 'scripts/real-core-isolation.mjs'))
  expect(init).toContain('--inside-run')
  expect(process.env.HOME).toBe(process.env.ODIN_REAL_CORE_ROOT)
  expect(process.env.HOME).toMatch(/^\/tmp\/odrc-/)
})

async function launch(real = false, scenario?: string, profile?: string): Promise<void> {
  // A given profile relaunches the same app state, as a restart would.
  root = profile ?? mkdtempSync(join(tmpdir(), 'od-a11y-'))
  if (!profile) for (const dir of ['config', 'data', 'cache', 'run']) mkdirSync(join(root, dir), { mode: 0o700 })
  const env: Record<string, string> = {
    PATH: '/usr/local/bin:/usr/bin:/bin', LANG: 'C.UTF-8', HOME: root,
    XDG_CONFIG_HOME: join(root, 'config'), XDG_DATA_HOME: join(root, 'data'),
    XDG_CACHE_HOME: join(root, 'cache'), XDG_RUNTIME_DIR: join(root, 'run'),
    DISPLAY: process.env.DISPLAY!, XAUTHORITY: process.env.XAUTHORITY!,
    DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS!,
    // No workstation system bus: a tested app never takes the host's logind locks.
    DBUS_SYSTEM_BUS_ADDRESS: `unix:path=${join(root, 'run', 'no-system-bus')}`,
    PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1'
  }
  if (real) {
    env.ODIN_DESKTOP_CORE_CMD = JSON.stringify([process.env.ODIN_DESKTOP_ENGINE_PYTHON, '-B', '-P', '-m', 'src'])
    // Native dialogs need the private bus in fixture lanes, but this fresh real-core lane must
    // report a missing vault rather than wait on an unqualified Secret Service unlock prompt.
    delete env.DBUS_SESSION_BUS_ADDRESS
  }
  else if (scenario) env.ODIN_DESKTOP_CORE_CMD = JSON.stringify(['/usr/bin/python3', '-B', join(appDir, 'test/e2e/accessibility-core.py'), scenario])
  // No colour-scheme emulation (Playwright's Electron default is light): the app's own theme drives the page.
  app = await electron.launch({ executablePath: require('electron'), args: [appDir, '--force-renderer-accessibility'],
    cwd: appDir, env, chromiumSandbox: true, colorScheme: null })
  page = await app.firstWindow()
  await expect(page.locator('.link.ready')).toBeVisible()
  launchEvidence = await app.evaluate(({ BrowserWindow }) => {
    // Electron's diagnostic method exists at runtime but is absent from its public TypeScript surface.
    const contents = BrowserWindow.getAllWindows()[0]!.webContents as unknown as {
      getLastWebPreferences: () => { sandbox: boolean; contextIsolation: boolean; nodeIntegration: boolean }
    }
    const preferences = contents.getLastWebPreferences()
    return { sandbox: preferences.sandbox, contextIsolation: preferences.contextIsolation,
      nodeIntegration: preferences.nodeIntegration, arguments: process.argv }
  })
  expect(launchEvidence).toMatchObject({ sandbox: true, contextIsolation: true, nodeIntegration: false })
  expect(JSON.stringify(launchEvidence)).not.toContain('--no-sandbox')
  // Debugger-side evaluation for the audit, not a CSP exception in the app.
  await page.evaluate(readFileSync(axePath, 'utf8'))
}

test.afterEach(async () => {
  if (app) {
    const child = app.process()
    await app.close()
    await expect.poll(() => child.exitCode !== null || child.signalCode !== null).toBe(true)
    await test.info().attach('isolation-cleanup', { body: JSON.stringify({ launch: launchEvidence,
      pidNamespace: readlinkSync('/proc/self/ns/pid'), outerNamespace: process.env.ODIN_REAL_CORE_OUTER_PID_NS,
      display: process.env.DISPLAY, electronPid: child.pid, exitCode: child.exitCode, signal: child.signalCode,
      profileRemoved: root ? (rmSync(root, { recursive: true, force: true }), !existsSync(root)) : true }), contentType: 'application/json' })
  } else if (root) rmSync(root, { recursive: true, force: true })
})

async function runAxe(rules: string[] | null = null): Promise<{ violations: unknown[]; incomplete: unknown[] }> {
  return page.evaluate(async (only) => {
    const axe = (window as unknown as { axe: { run: (doc: Document, options?: object) => Promise<{ violations: unknown[]; incomplete: unknown[] }> } }).axe
    const result = await axe.run(document, only ? { runOnly: { type: 'rule', values: only } } : {})
    return { violations: result.violations, incomplete: result.incomplete }
  }, rules)
}

/** Colour contrast in the theme not in effect: the page's colour scheme drives every theme token. */
async function contrastInOtherTheme(name: string): Promise<void> {
  const dark = await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)
  const other = dark ? 'light' : 'dark'
  await page.emulateMedia({ colorScheme: other })
  try {
    expect(await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)).toBe(!dark)
    const findings = await runAxe(['color-contrast'])
    await test.info().attach(`axe-${name}-${other}`, { body: JSON.stringify(findings, null, 2), contentType: 'application/json' })
    expect(findings.violations, `colour contrast on ${name} in the ${other} theme`).toEqual([])
  } finally {
    await page.emulateMedia({ colorScheme: null })
  }
}

async function audit(name: string): Promise<void> {
  const findings = await runAxe()
  await test.info().attach(`axe-${name}`, { body: JSON.stringify(findings, null, 2), contentType: 'application/json' })
  expect(findings.violations, `axe findings on ${name}`).toEqual([])
  await contrastInOtherTheme(name)
}

async function tabTo(target: Locator, reverse = false): Promise<void> {
  await expect(target).toBeVisible()
  for (let n = 0; n < 200; n++) {
    if (await target.evaluate((el) => el === document.activeElement)) {
      const focus = await target.evaluate((el) => {
        const s = getComputedStyle(el)
        const frame = el.matches('.composer-box textarea') ? el.closest('.composer-box') : null
        const frameStyle = frame ? getComputedStyle(frame) : null
        // The same frame without the focus in it. A look may define its colours in any CSS form, so ask the page.
        const idle = frame?.cloneNode(false) as HTMLElement | undefined
        if (idle) { idle.style.cssText = 'position: absolute; visibility: hidden'; frame!.after(idle) }
        const idleBorder = idle ? getComputedStyle(idle).borderTopColor : null
        idle?.remove()
        return { visible: el.matches(':focus-visible'), outline: s.outlineStyle, width: s.outlineWidth,
          composer: frame ? { focused: frame.matches(':focus-within'), border: frameStyle!.borderTopColor,
            width: frameStyle!.borderTopWidth, shadow: s.boxShadow, idleBorder } : null }
      })
      expect(focus.visible).toBe(true)
      if (focus.composer) {
        // Only Message delegates focus to its outer frame. All other controls retain rings.
        expect(focus.outline).toBe('none')
        expect(focus.composer.shadow).toBe('none')
        expect(focus.composer.focused).toBe(true)
        expect(focus.composer.idleBorder).toBeTruthy()
        expect(focus.composer.border).not.toBe(focus.composer.idleBorder)
        expect(parseFloat(focus.composer.width)).toBeGreaterThanOrEqual(1)
      } else {
        expect(focus.outline).not.toBe('none')
        expect(parseFloat(focus.width)).toBeGreaterThanOrEqual(2)
      }
      return
    }
    await page.keyboard.press(reverse ? 'Shift+Tab' : 'Tab')
  }
  throw new Error(`Not keyboard reachable: ${await target.getAttribute('aria-label') ?? await target.textContent()}`)
}

async function activate(target: Locator): Promise<void> {
  await tabTo(target)
  await page.keyboard.press('Enter')
}

async function send(text: string, shortcut = 'Enter'): Promise<void> {
  const box = page.getByRole('textbox', { name: 'Message', exact: true })
  await tabTo(box)
  await page.keyboard.press('Control+a')
  await page.keyboard.insertText(text)
  await page.keyboard.press(shortcut)
}

async function ax(name: string): Promise<string> {
  const session = await page.context().newCDPSession(page)
  await session.send('Accessibility.enable')
  const tree = await session.send('Accessibility.getFullAXTree')
  await session.detach()
  await test.info().attach(`ax-${name}`, { body: JSON.stringify(tree, null, 2), contentType: 'application/json' })
  const controls = new Set(['button', 'textbox', 'searchbox', 'combobox', 'checkbox', 'switch', 'radio', 'spinbutton', 'menuitem', 'slider'])
  expect(tree.nodes.filter((node) => !node.ignored && controls.has(String(node.role?.value)) && !String(node.name?.value ?? '').trim()),
    `unnamed controls in real Chromium AX tree on ${name}`).toEqual([])
  return JSON.stringify(tree)
}

async function settingsSection(name: string): Promise<void> {
  if (name === 'Advanced settings') {
    await settingsSection('General')
    await activate(page.getByRole('button', { name, exact: true }))
    await expect(page.locator('#settings-section-title')).toHaveText(name)
    return
  }
  if (name === 'Memory and knowledge' || name === 'Usage, logs and audit') {
    await settingsSection('Data and privacy')
    const subsection = page.getByRole('navigation', { name: 'Data and privacy subsections' }).getByRole('button', { name, exact: true })
    await activate(subsection)
    await expect(subsection).toHaveAttribute('aria-current', 'page')
    return
  }
  const destination = page.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name, exact: true })
  await activate(destination)
  await expect(destination).toHaveAttribute('aria-current', 'page')
  await expect(page.locator('#settings-section-title')).toHaveText(name)
}

async function typeField(field: Locator, value: string): Promise<void> {
  await tabTo(field)
  await page.keyboard.press('Control+a')
  await page.keyboard.insertText(value)
}

test('fixture baseline audit', async () => {
  await launch()
  await audit('chat')
  await page.keyboard.press('Control+,')
  await audit('general')
})

test('theme choice applies to the page and window, keeps focus and survives a restart', async () => {
  await launch()
  const pageDark = (): Promise<boolean> => page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)
  const native = (): Promise<{ source: string; dark: boolean; background: string }> => app.evaluate(({ nativeTheme, BrowserWindow }) => ({
    source: nativeTheme.themeSource, dark: nativeTheme.shouldUseDarkColors,
    background: BrowserWindow.getAllWindows()[0]!.getBackgroundColor().toLowerCase()
  }))
  const background = (dark: boolean): string => (dark ? '#0e1115' : '#f5f7f9')
  const initial = await native()
  expect(initial.source).toBe('system')
  const startDark = await pageDark()
  expect(initial).toMatchObject({ dark: startDark, background: background(startDark) })
  const chosen = startDark ? 'light' : 'dark'
  await activate(page.getByRole('button', { name: `Switch to ${chosen} theme`, exact: true }))
  await expect.poll(pageDark).toBe(!startDark)
  expect(await native()).toEqual({ source: chosen, dark: !startDark, background: background(!startDark) })
  const back = page.getByRole('button', { name: `Switch to ${startDark ? 'dark' : 'light'} theme`, exact: true })
  await expect(back).toBeFocused()
  await audit(`theme-${chosen}`)
  // The choice is saved with the app's preferences and applied before the window paints on the next start.
  const profile = root
  const child = app.process()
  await app.close()
  await expect.poll(() => child.exitCode !== null || child.signalCode !== null).toBe(true)
  await launch(false, undefined, profile)
  expect(await native()).toEqual({ source: chosen, dark: !startDark, background: background(!startDark) })
  expect(await pageDark()).toBe(!startDark)
  await activate(page.getByRole('button', { name: `Switch to ${startDark ? 'dark' : 'light'} theme`, exact: true }))
  await expect.poll(pageDark).toBe(startDark)
  expect((await native()).source).toBe(startDark ? 'dark' : 'light')
  // General's theme choice returns to following the system, by keyboard, and says which choice is current.
  await page.keyboard.press('Control+,')
  // B3 uses native segmented buttons. Tab and Space activate the System choice,
  // retaining the keyboard, focus, native theme and persistence assertions.
  const theme = page.getByRole('group', { name: 'Theme', exact: true })
  const system = theme.getByRole('button', { name: 'System', exact: true })
  await tabTo(system)
  await page.keyboard.press('Space')
  await expect(system).toHaveAttribute('aria-pressed', 'true')
  await expect(system).toBeFocused()
  await expect.poll(async () => (await native()).source).toBe('system')
  expect(await pageDark()).toBe(initial.dark)
  await audit('theme-general')
})

test('settings section audit inventory', async () => {
  await launch()
  await page.keyboard.press('Control+,')
  const nav = page.getByRole('navigation', { name: 'Settings sections' })
  const labels = await nav.locator('.settings-nav-item').allTextContents()
  const findings: Record<string, unknown> = {}
  expect(labels).toEqual(['General', 'Themes', 'Models and providers', 'Personality', 'Tools', 'Skills', 'MCP servers', 'Hosts and access', 'Work', 'Data and privacy'])
  for (const label of labels) {
    await settingsSection(label)
    findings[label] = await runAxe()
    await contrastInOtherTheme(`settings-${label}`)
    await ax(`settings-${label}`)
  }
  for (const label of ['Memory and knowledge', 'Usage, logs and audit', 'Advanced settings']) {
    await settingsSection(label)
    findings[label] = await runAxe()
    await contrastInOtherTheme(`settings-${label}`)
    await ax(`settings-${label}`)
  }
  await test.info().attach('axe-settings-inventory', { body: JSON.stringify(findings, null, 2), contentType: 'application/json' })
  expect(Object.entries(findings).filter(([, v]) => (v as { violations: unknown[] }).violations.length)).toEqual([])
})

test('keyboard chat, code and results, native attach cancel and save', async () => {
  await launch()
  await activate(page.getByRole('button', { name: 'New chat', exact: true }))
  await send('file report script keyboard result\n```text\nkeyboard-code\n```')
  await expect(page.locator('.msg.assistant')).toContainText('keyboard result')
  await audit('results')
  const results = await ax('results')
  expect(results).toContain('Echo:')
  await activate(page.locator('.msg.assistant').getByRole('button', { name: /^Copy Odin message/ }))
  await activate(page.locator('.msg.assistant').getByRole('button', { name: 'Copy as Markdown', exact: true }))
  await expect.poll(async () => app.evaluate(({ clipboard }) => clipboard.readText())).toContain('keyboard result')
  await activate(page.locator('.msg.assistant .code-copy').first())
  await expect.poll(async () => app.evaluate(({ clipboard }) => clipboard.readText())).toContain('keyboard-code')
  await activate(page.locator('.report').getByRole('button', { name: 'Next page of Health report', exact: true }))
  await expect(page.locator('.report')).toContainText('Page 2')
  await activate(page.locator('.report').getByRole('button', { name: 'Previous page of Health report', exact: true }))
  await expect(page.locator('.report')).toContainText('Page 1')
  await activate(page.locator('.report').getByRole('button', { name: 'Copy page of Health report', exact: true }))
  await expect.poll(async () => app.evaluate(({ clipboard }) => clipboard.readText())).toContain('Stored result, page 1 of 3')

  // Native dialogs run only on the namespace's Xvfb display/private bus. No dialog mock, mouse or workstation input.
  await activate(page.getByRole('button', { name: 'Attach files', exact: true }))
  await nativeKey('Escape', 'Attach files')
  await expect(page.locator('.attachments')).toHaveCount(0)
  const chosen = join(root, 'keyboard-attachment.txt')
  writeFileSync(chosen, 'keyboard-only attachment\n')
  await activate(page.getByRole('button', { name: 'Attach files', exact: true }))
  await nativeFile(chosen, 'Attach files')
  await expect(page.locator('.attachment')).toContainText('keyboard-attachment.txt')
  await activate(page.locator('.attachment').getByRole('button', { name: /Remove/ }))
  await expect(page.locator('.attachments')).toHaveCount(0)

  const file = page.locator('.file-card').filter({ hasText: 'notes.txt' })
  const saved = join(root, 'keyboard-saved.txt')
  await activate(file.getByRole('button', { name: /Save/ }))
  await nativeFile(saved, 'Save file')
  await expect.poll(() => existsSync(saved)).toBe(true)
  expect(readFileSync(saved, 'utf8')).toContain('Generated notes')
})

async function nativeWindow(title: string): Promise<string> {
  let id = ''
  await expect.poll(() => {
    try {
      id = execFileSync('xdotool', ['search', '--onlyvisible', '--name', `^${title}$`], { encoding: 'utf8' }).trim().split('\n')[0] ?? ''
      return Boolean(id)
    } catch { return false }
  }).toBe(true)
  return id
}

async function nativeKey(key: string, title: string): Promise<void> {
  const id = await nativeWindow(title)
  execFileSync('xdotool', ['windowfocus', '--sync', id])
  execFileSync('xdotool', ['key', '--clearmodifiers', key])
}

async function nativeFile(path: string, title: string): Promise<void> {
  await nativeKey('ctrl+l', title)
  execFileSync('xdotool', ['key', '--clearmodifiers', 'ctrl+a'])
  if (title === 'Save file') {
    execFileSync('xdotool', ['type', '--clearmodifiers', '--delay', '1', dirname(path)])
    execFileSync('xdotool', ['key', '--clearmodifiers', 'Return'])
    await expect.poll(() => nativeDialogState(title).some((node) => node.role === 'toggle button' && node.name === basename(dirname(path)) && node.checked)).toBe(true)
    execFileSync('xdotool', ['key', '--clearmodifiers', 'alt+n', 'ctrl+a'])
    await expect.poll(() => nativeDialogState(title).some((node) => node.role === 'text' && node.focused && node.editable)).toBe(true)
    execFileSync('xdotool', ['type', '--clearmodifiers', '--delay', '1', basename(path)])
    await expect.poll(() => nativeDialogState(title).some((node) => node.role === 'text' && node.focused && node.text === basename(path))).toBe(true)
    await expect.poll(() => nativeDialogState(title).some((node) => node.role === 'push button' && node.name === 'Save' && node.enabled)).toBe(true)
    execFileSync('xdotool', ['key', '--clearmodifiers', 'alt+s'])
    return
  }
  execFileSync('xdotool', ['type', '--clearmodifiers', '--delay', '1', path])
  execFileSync('xdotool', ['key', '--clearmodifiers', 'Return'])
}

function nativeDialogState(title: string): Array<{ role: string; name: string; focused: boolean; checked: boolean; editable: boolean; enabled: boolean; text?: string }> {
  // Read-only AT-SPI observations, restricted to the exact chooser on the
  // isolation runner's private bus. Input still travels exclusively by keys.
  return JSON.parse(execFileSync('/usr/bin/python3', ['-c', `
import gi, json
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi
rows = []
def walk(node, depth=0, selected=False):
    if depth > 15 or len(rows) > 1500: return
    try:
        role = node.get_role_name()
        selected = selected or (role == 'file chooser' and node.get_name() == ${JSON.stringify(title)})
        states = node.get_state_set()
        row = {'role': role, 'name': node.get_name(), 'focused': states.contains(Atspi.StateType.FOCUSED),
               'checked': states.contains(Atspi.StateType.CHECKED), 'editable': states.contains(Atspi.StateType.EDITABLE),
               'enabled': states.contains(Atspi.StateType.ENABLED)}
        if role in ('text', 'entry', 'password text'):
            row['text'] = Atspi.Text.get_text(node, 0, -1)
        if selected: rows.append(row)
        for i in range(node.get_child_count()): walk(node.get_child_at_index(i), depth + 1, selected)
    except Exception: pass
walk(Atspi.get_desktop(0))
print(json.dumps(rows))
`], { encoding: 'utf8', timeout: 5000 }))
}

test('keyboard menus, modal trapping, restored focus and conversation children', async () => {
  await launch()
  // A chat exists from its first message on.
  await activate(page.getByRole('button', { name: 'New chat', exact: true }))
  await expect(page.locator('.conv-row')).toHaveCount(0)
  await send('keyboard menu topic')
  await expect(page.locator('.msg.assistant')).toContainText('keyboard menu topic')
  const opener = page.getByRole('button', { name: /Actions for/ }).last()
  await activate(opener)
  const menu = page.getByRole('menu')
  await expect(menu.getByRole('menuitem', { name: 'Rename…' })).toBeFocused()
  await page.keyboard.press('End')
  await expect(menu.getByRole('menuitem', { name: 'Delete…' })).toBeFocused()
  await page.keyboard.press('Home')
  await expect(menu.getByRole('menuitem', { name: 'Rename…' })).toBeFocused()
  await page.keyboard.press('Enter')
  const modal = page.getByRole('dialog', { name: 'Rename conversation' })
  await expect(modal.getByRole('textbox', { name: 'Title' })).toBeFocused()
  await page.keyboard.press('Control+,')
  await expect(modal.getByRole('textbox', { name: 'Title' })).toBeFocused()
  await expect(page.getByRole('main', { name: 'Settings', exact: true })).toHaveCount(0)
  for (let n = 0; n < 8; n++) {
    await page.keyboard.press('Tab')
    expect(await modal.evaluate((el) => el.contains(document.activeElement))).toBe(true)
  }
  for (let n = 0; n < 5; n++) {
    await page.keyboard.press('Shift+Tab')
    expect(await modal.evaluate((el) => el.contains(document.activeElement))).toBe(true)
  }
  const modalTree = JSON.parse(await ax('rename-modal'))
  expect(modalTree.nodes.some((n: any) => !n.ignored && n.role?.value === 'dialog')).toBe(true)
  expect(modalTree.nodes.some((n: any) => !n.ignored && n.name?.value === 'Attach files')).toBe(false)
  await audit('rename-modal')
  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)
  await expect(opener).toBeFocused()
  await page.keyboard.press('Enter')
  await page.keyboard.press('Escape')
  await expect(opener).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(menu.getByRole('menuitem').first()).toBeFocused()
  const entries = await menu.getByRole('menuitem').allTextContents()
  for (const entry of entries.slice(1, entries.indexOf('New thread from here') + 1)) {
    await page.keyboard.press('ArrowDown')
    await expect(menu.getByRole('menuitem', { name: entry, exact: true })).toBeFocused()
  }
  await expect(menu.getByRole('menuitem', { name: 'New thread from here' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('.inherited')).toContainText('continued from')
  await activate(page.getByRole('button', { name: 'Open the original', exact: true }))
  await expect(page.locator('.inherited')).toHaveCount(0)
})

test('keyboard running task steer queue stop and guarded resume', async () => {
  await launch()
  await page.evaluate(() => {
    (window as any).taskAnnouncements = []
    new MutationObserver(() => (window as any).taskAnnouncements.push(document.querySelector('.chat-announcement')?.textContent))
      .observe(document.querySelector('.chat-announcement')!, { childList: true, subtree: true, characterData: true })
  })
  await send('slow keyboard task')
  await expect(page.locator('.working')).toBeVisible()
  await send('keyboard steer')
  const steer = page.locator('.steer-message')
  await expect(steer).toContainText('keyboard steer')
  await expect(steer.locator('.steer-state')).toHaveText('waiting for Odin to read it')
  // Once Odin has read it, it is a message like any other.
  await expect(steer.locator('.steer-state')).toHaveCount(0)
  await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toHaveAccessibleDescription(/Enter to steer .* Ctrl\+Enter to queue/)
  await send('queued keyboard follow up', 'Control+Enter')
  await expect(page.locator('.queued')).toBeVisible()
  await audit('busy-queued')
  await ax('busy-queued-consumed')
  await activate(page.getByRole('button', { name: 'Stop the current task', exact: true }))
  await expect(page.locator('.msg.assistant')).toContainText('queued keyboard follow up')
  await expect(page.locator('.working')).toHaveCount(0)
  await send('interrupt keyboard task')
  await expect(page.locator('.resume-banner')).toBeVisible()
  await expect(page.locator('.resume-banner')).toContainText('continue')
  await expect(page.locator('.resume-banner')).toContainText('resume')
  await audit('suspended-resume-banner')
  expect(await ax('suspended-resume-banner')).toContain('continue')
  await activate(page.locator('.resume-banner').getByRole('button', { name: /Resume/ }))
  await expect(page.locator('.resume-banner')).toHaveCount(0)
  await expect(page.locator('.msg.assistant').last()).toContainText('interrupt keyboard task')
  await send('unknown keyboard effect')
  await expect(page.locator('.resume-banner')).toContainText('reconciled')
  expect(await ax('unknown-outcome')).toContain('unknown')
  const announcements = await page.evaluate(() => (window as any).taskAnnouncements as string[])
  expect(announcements.join('\n')).toContain('queued')
  expect(announcements.join('\n')).toContain('Steer added to Odin’s context')
  expect(announcements.join('\n')).toContain('unknown outcome')
  await test.info().attach('queued-consumed-unknown-announcements', { body: JSON.stringify(announcements), contentType: 'application/json' })
})

test('search remains navigable while loading and opens the current message', async () => {
  await launch()
  await send('searchable keyboard anchor')
  await expect(page.locator('.msg.assistant')).toContainText('searchable keyboard anchor')
  await page.keyboard.press('Control+Shift+f')
  const search = page.getByRole('searchbox', { name: 'Search all conversations', exact: true })
  await expect(search).toBeFocused()
  await page.keyboard.type('searchable')
  await page.keyboard.press('Enter')
  await expect(page.locator('.search-hits .hit')).toHaveCount(2)
  await audit('search-results')
  await activate(page.locator('.search-hits .hit').first())
  await expect(page.locator('.msg.highlight')).toContainText('searchable')
  await ax('search-highlight')
})

test('200 percent zoom reflow, reduced motion and keyboard view menu', async () => {
  await launch()
  await send('slow reflow keyboard')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const mark = page.locator('.working .orbit')
  await expect(mark).toBeVisible()
  expect(await mark.evaluate((el) => [el, ...el.querySelectorAll('*')].map((part) => getComputedStyle(part).animationName).filter((name) => name !== 'none'))).toEqual([])
  await nativeKey('ctrl+0', 'Odin')
  await nativeKey('ctrl+plus', 'Odin')
  await expect.poll(async () => app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.webContents.getZoomFactor())).toBeGreaterThan(1)
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.webContents.setZoomFactor(2))
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await audit('zoom-chat')
  const zoomChat = join(appDir, 'test-results/zoom-chat-200.png')
  execFileSync('import', ['-window', 'root', zoomChat])
  await test.info().attach('zoom-chat-200', { path: zoomChat, contentType: 'image/png' })
  await page.keyboard.press('Control+,')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await audit('zoom-settings')
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.webContents.setZoomFactor(4))
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await audit('zoom-settings-400')
  await tabTo(page.locator('.settings-body'))
  expect(await page.locator('.settings-body').evaluate((el) => el.clientHeight)).toBeGreaterThan(25)
  await tabTo(page.locator('.settings-close'))
  const zoomSettings = join(appDir, 'test-results/zoom-settings-400.png')
  execFileSync('import', ['-window', 'root', zoomSettings])
  await test.info().attach('zoom-settings-400', { path: zoomSettings, contentType: 'image/png' })
  await activate(page.getByRole('button', { name: /Back to chat/ }))
  await nativeKey('ctrl+0', 'Odin')
  await expect.poll(async () => app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.webContents.getZoomFactor())).toBe(1)
})

test('real core keyboard status usage and every real settings or unavailable service panel', async () => {
  await launch(true)
  const skillCode = readFileSync(join(appDir, 'test/harmless-skill.py'), 'utf8')
  const saved = await page.evaluate(async (code) => (window as any).odin.skillsSave({ name: 'slice4_constant', code, create: true }), skillCode)
  expect(saved.ok).toBe(true)
  await send('/status')
  await expect(page.getByRole('region', { name: 'Status', exact: true }).locator('.panel-text')).toContainText(`Odin v${appVersion}`)
  await send('/usage')
  await expect(page.getByRole('region', { name: 'Usage, 7d', exact: true }).locator('.panel-text')).toContainText('settled turns 0')
  await expect(page.locator('#connection-details')).not.toContainText('Usage is unavailable in this core')
  await audit('real-core-chat')
  expect(await ax('real-core-chat')).not.toContain('Echo:')
  await page.keyboard.press('Control+,')
  const nav = page.getByRole('navigation', { name: 'Settings sections' })
  // Ten stable primary destinations; secondary destinations are audited explicitly below.
  await expect(nav.getByRole('button', { name: 'Data and privacy', exact: true })).toBeVisible()
  const labels = await nav.locator('.settings-nav-item').allTextContents()
  expect(labels).toEqual(['General', 'Themes', 'Models and providers', 'Personality', 'Tools', 'Skills', 'MCP servers', 'Hosts and access', 'Work', 'Data and privacy'])
  for (const label of labels) {
    // Real Tools has the full catalog, potentially hundreds of controls. Walk
    // backwards from its first status control to the settings navigation rather
    // than treating a >200-tab forward circuit as proof of inaccessible nav.
    const section = nav.getByRole('button', { name: label, exact: true })
    await tabTo(section, label === 'Skills')
    await page.keyboard.press('Enter')
    await expect(section).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('#settings-section-title')).toHaveText(label)
    if (label === 'Skills') {
      const panel = page.getByRole('region', { name: 'Skills', exact: true })
      await expect(panel).toContainText('slice4_constant')
      await expect(panel).not.toContainText('Skills is unavailable in this core')
      await activate(panel.getByRole('button', { name: 'Open slice4_constant', exact: true }))
      await tabTo(page.getByRole('textbox', { name: 'Skill code', exact: true }))
      await expect(panel).not.toContainText('Test is unavailable in this core.')
      const editor = page.getByRole('region', { name: 'Skill editor', exact: true })
      const testSkill = editor.getByRole('button', { name: 'Test slice4_constant', exact: true })
      await expect(testSkill).toBeEnabled()
      await activate(testSkill)
      await expect(editor.locator('.manage-json')).toHaveText('harmless constant')
      await expect(editor.locator('.manage-json')).not.toHaveClass(/warn/)
      await expect(panel.locator('.manage-count')).toHaveText('1 runs')
    }
    if (label === 'MCP servers') {
      const panel = page.getByRole('region', { name: 'MCP servers', exact: true })
      await expect(panel.locator('.manage-row')).toHaveCount(0)
      await expect(panel).not.toContainText('MCP is unavailable in this core')
      await activate(panel.getByRole('button', { name: 'Add server', exact: true }))
      await tabTo(page.getByRole('textbox', { name: 'Executable', exact: true }))
      await activate(page.getByRole('button', { name: 'Cancel MCP server changes', exact: true }))
      await expect(page.getByRole('dialog', { name: 'Add MCP server', exact: true })).toHaveCount(0)
    }
    if (label === 'Tools') {
      // D17 fresh settings enable the browser; this source-tree profile has no qualified bundle.
      const browser = page.getByRole('region', { name: 'Browser runtime', exact: true })
      await expect(browser).toContainText('unavailable')
      await expect(browser).toContainText('Not ready')
      await activate(browser.getByRole('button', { name: 'Refresh status for browser', exact: true }))
      await expect(browser).toContainText('unavailable')
    }
    if (label === 'Data and privacy') {
      await audit('real-Memory and knowledge')
      await ax('real-Memory and knowledge')
      await settingsSection('Usage, logs and audit')
      const computer = page.getByRole('region', { name: 'Computer use', exact: true })
      await expect(computer).toContainText('No computer-use session is reported.')
      await expect(computer).toContainText('Desktop input is unavailable.')
      await expect(computer.getByRole('button', { name: 'Reconcile', exact: true })).toHaveCount(0)
      const usage = page.getByRole('region', { name: 'Usage', exact: true })
      await expect(usage.getByRole('combobox', { name: 'Period', exact: true })).toBeVisible()
      // Step 8 part 4 composes the real usage rollup: served history, not 'not enabled'.
      await expect(usage).toContainText('settled turns 0')
      // Odin's boot backfill moves fresh usage from unknown to measured zero.
      await expect(usage).toContainText(/\((?:measured|not measured: Odin doesn't know this value)\)/)
      await expect(usage).not.toContainText('Usage is unavailable in this core')
    }
    if (label === 'Work') {
      await expect(page.getByRole('region', { name: 'Schedules', exact: true })).toContainText('No schedules yet.')
      await expect(page.getByRole('region', { name: 'Running work', exact: true })).toContainText('Nothing is running.')
      await expect(page.locator('.settings-body')).not.toContainText('Work (agents, tasks, loops, processes, workflows and schedules) is unavailable')
      const ingress = page.getByRole('region', { name: 'Webhook ingress', exact: true })
      await expect(ingress.getByTestId('webhook-ingress-status')).toContainText('Disabled')
      await tabTo(ingress.getByRole('switch', { name: 'Accept incoming webhooks', exact: true }))
      await tabTo(ingress.getByRole('textbox', { name: 'Listen address', exact: true }))
      await activate(page.getByRole('button', { name: 'New schedule', exact: true }))
      const form = page.getByRole('region', { name: 'Schedule form', exact: true })
      await tabTo(form.getByRole('radio', { name: 'On a webhook trigger', exact: true }))
      await page.keyboard.press('Space')
      await tabTo(form.getByRole('combobox', { name: 'Trigger source', exact: true }))
      await tabTo(form.getByRole('textbox', { name: 'Trigger event', exact: true }))
      await page.keyboard.insertText('push')
      await tabTo(form.getByRole('textbox', { name: 'Repository filter', exact: true }))
      await audit('real-webhook-trigger-editor')
      const triggerTree = await ax('real-webhook-trigger-editor')
      expect(triggerTree).toContain('Trigger event')
      await activate(form.getByRole('button', { name: 'Cancel', exact: true }))
    }
    await audit(`real-${label}`)
    await ax(`real-${label}`)
  }
  await settingsSection('Advanced settings')
  await audit('real-Advanced settings')
  await ax('real-Advanced settings')
})

test('keyboard settings edits, field-associated errors, secrets and provider code AX privacy', async () => {
  await launch()
  await page.keyboard.press('Control+,')
  await tabTo(page.getByRole('switch', { name: 'Quiet hours', exact: true }))
  await page.keyboard.press('Space')
  await tabTo(page.getByLabel('Quiet hours start', { exact: true }))
  await tabTo(page.getByLabel('Quiet hours end', { exact: true }))
  await audit('quiet-hours')
  const quiet = JSON.parse(await ax('quiet-hours'))
  for (const name of ['Quiet hours start', 'Quiet hours end']) {
    expect(quiet.nodes.some((n: any) => !n.ignored && n.name?.value === name)).toBe(true)
  }

  await settingsSection('Tools')
  await activate(page.getByRole('button', { name: 'Parameters for read_file', exact: true }))
  await expect(page.locator('#tool-parameters-read_file')).toContainText('properties')
  await activate(page.getByText('More options', { exact: true }))
  const timeout = page.getByRole('spinbutton', { name: 'Default, in seconds', exact: true })
  await typeField(timeout, '0')
  await activate(page.getByRole('button', { name: 'Save timeouts', exact: true }))
  await expect(timeout).toHaveAttribute('aria-invalid', 'true')
  await expect(timeout).toHaveAttribute('aria-describedby', 'tool-timeout-error')
  const errors = JSON.parse(await ax('field-error'))
  expect(errors.nodes.some((n: any) => !n.ignored && n.description?.value?.includes('above zero'))).toBe(true)
  await audit('timeout-validation')
  await typeField(timeout, '301')
  await activate(page.getByRole('button', { name: 'Save timeouts', exact: true }))
  await expect(timeout).not.toHaveAttribute('aria-invalid', 'true')

  await settingsSection('Models and providers')
  await activate(page.getByRole('button', { name: 'Configure OpenAI-compatible', exact: true }))
  const secret = page.locator('[id="settings-curated-openai_compatible.api_key"]')
  const secretSchema = await page.evaluate(() => window.odin.settingsSchema())
  expect(secretSchema.ok).toBe(true)
  if (secretSchema.ok) expect(secretSchema.result.fields.find((field) => field.path === 'openai_compatible.api_key')).toMatchObject({ sensitivity: 'sensitive', secret_route: 'secrets.set' })
  await expect(secret).toBeEnabled()
  const sentinel = 'fixture-only-private-a11y-value'
  await typeField(secret, sentinel)
  expect(await ax('secret-editing')).not.toContain(sentinel)
  await activate(page.getByRole('button', { name: /^(Store|Replace) OpenAI-compatible API key$/ }))
  await expect(secret).toHaveValue('')
  expect(await ax('secret-saved')).not.toContain(sentinel)
  await activate(page.getByRole('button', { name: 'Add account', exact: true }))
  await expect(page.locator('.login-code')).toBeVisible()
  const code = (await page.locator('.login-code').textContent())!
  expect(await ax('provider-code')).toContain(code)
  await activate(page.getByRole('button', { name: 'Copy sign-in code', exact: true }))
  await expect.poll(async () => app.evaluate(({ clipboard }) => clipboard.readText())).toBe(code)
  await audit('provider-code')
  await activate(page.getByRole('button', { name: 'Stop waiting', exact: true }))
  await expect(page.locator('.login-code')).toHaveCount(0)
  expect(await ax('provider-code-closed')).not.toContain(code)
})

test('keyboard management disclosures and editor forms are named and auditable', async () => {
  await launch()
  await page.keyboard.press('Control+,')
  await settingsSection('Skills')
  await activate(page.getByRole('button', { name: 'Open weather', exact: true }))
  await tabTo(page.getByRole('textbox', { name: 'Skill code', exact: true }))
  await audit('skill-editor')

  await settingsSection('MCP servers')
  await activate(page.getByRole('button', { name: 'More actions for LMMS', exact: true }))
  // Native menu items use roving focus, not the page's Tab order.
  const mcpMenu = page.getByRole('menu', { name: 'More actions for LMMS', exact: true })
  await expect(mcpMenu.getByRole('menuitem', { name: 'Reconnect LMMS', exact: true })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await expect(mcpMenu.getByRole('menuitem', { name: 'Tools for LMMS', exact: true })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('.mcp-tools')).toContainText('create_track')
  await activate(page.getByRole('button', { name: 'Add server', exact: true }))
  await tabTo(page.getByRole('textbox', { name: 'Executable', exact: true }))
  await activate(page.getByRole('button', { name: 'Add a header', exact: true }))
  await tabTo(page.getByLabel('Header value 1', { exact: true }))
  await audit('mcp-editor')
  await activate(page.getByRole('button', { name: 'Cancel MCP server changes', exact: true }))
  await expect(page.getByRole('dialog', { name: 'Add MCP server', exact: true })).toHaveCount(0)

  await settingsSection('Hosts and access')
  const enroll = page.getByRole('button', { name: /^Enroll trusted key for host / }).first()
  await activate(enroll)
  const enrollment = page.getByRole('region', { name: 'Host enrollment', exact: true })
  await expect(enrollment).toContainText('Test the connection')
  await expect(enrollment).toContainText('Candidate key:')
  await expect(page.getByRole('button', { name: 'Save and activate', exact: true })).toHaveCount(0)
  await tabTo(page.getByRole('button', { name: 'Test the connection', exact: true }))
  await audit('legacy-trusted-key-enrollment')
  await activate(enrollment.getByRole('button', { name: 'Back', exact: true }))
  await expect(enrollment).toContainText('Check the host\'s key yourself')
  await expect(enrollment.getByRole('textbox', { name: 'Expected fingerprints', exact: true })).not.toHaveValue('')
  await expect(enrollment.getByRole('button', { name: 'Scan and compare', exact: true })).toBeVisible()
  await activate(enrollment.getByRole('button', { name: 'Cancel', exact: true }))
  await activate(page.getByRole('button', { name: 'Add host', exact: true }))
  await expect(page.getByRole('dialog', { name: 'Add host', exact: true })).toBeVisible()
  await tabTo(page.getByRole('textbox', { name: 'Alias', exact: true }))
  await audit('host-enrollment')

  // Add host is now a native modal. Finish the enrollment before navigating;
  // Tab correctly cannot reach the inert Settings navigation while it is open.
  await activate(page.getByRole('region', { name: 'Host enrollment', exact: true }).getByRole('button', { name: 'Cancel', exact: true }))
  await expect(page.getByRole('dialog', { name: 'Add host', exact: true })).toHaveCount(0)
  // Removing the native dialog leaves no focus-owner promise. Ground the next
  // keyboard traversal on its still-rendered opener, without scripted focus.
  await tabTo(page.getByRole('button', { name: 'Add host', exact: true }))
  await expect(page.getByRole('button', { name: 'Add host', exact: true })).toBeFocused()

  await settingsSection('Work')
  await activate(page.getByRole('button', { name: /^Edit schedule / }).first())
  await audit('schedule-editor')
  await activate(page.getByRole('region', { name: 'Schedule form', exact: true }).getByRole('button', { name: 'Cancel', exact: true }))
  await expect(page.getByRole('dialog', { name: /^Edit schedule / })).toHaveCount(0)
  await tabTo(page.getByRole('button', { name: /^Edit schedule / }).first())
  await expect(page.getByRole('button', { name: /^Edit schedule / }).first()).toBeFocused()

  await settingsSection('Memory and knowledge')
  await activate(page.getByRole('button', { name: 'Open Everywhere memory', exact: true }))
  await expect(page.getByRole('table', { name: 'Everywhere memory entries' })).toBeVisible()
  await audit('memory-disclosure')
  await settingsSection('Usage, logs and audit')
  await tabTo(page.getByRole('searchbox', { name: 'Search the audit', exact: true }))
  await tabTo(page.getByRole('combobox', { name: 'Period', exact: true }))
  await tabTo(page.getByRole('searchbox', { name: 'Search the logs', exact: true }))
  await tabTo(page.getByRole('combobox', { name: 'Level', exact: true }))
  await audit('record-filters')
  await settingsSection('Personality')
  await tabTo(page.getByRole('combobox', { name: 'Preset', exact: true }))
  await tabTo(page.getByRole('textbox', { name: 'Name', exact: true }))
  await audit('personality-presets')
  await settingsSection('Advanced settings')
  await tabTo(page.locator('.settings-body'))
  await audit('advanced-settings')
})

test('real-shape service failure cards and readiness are accessible without claiming native input', async () => {
  // Explicit fixture AX lane; real lifecycle/redaction are independently proved
  // by the actual-core Broker suite, never by these displayed fixture strings.
  await launch(false, 'services-real-shape')
  await page.keyboard.press('Control+,')
  await settingsSection('Skills')
  const broken = page.getByRole('region', { name: 'Skills', exact: true }).locator('.manage-row').filter({ hasText: 'broken_sync' })
  await expect(broken).toContainText('Syntax error')
  await expect(broken.getByRole('button', { name: 'Test broken_sync', exact: true })).toBeDisabled()
  await audit('failed-skill-card')
  expect(await ax('failed-skill-card')).toContain('broken_sync')
  await settingsSection('MCP servers')
  const servers = page.getByRole('region', { name: 'MCP servers', exact: true })
  await expect(servers).toContainText('LMMS')
  await expect(servers).toContainText('Profile keyring is unavailable or locked')
  await activate(servers.getByRole('button', { name: 'More actions for locked-local', exact: true }))
  await expect(page.getByRole('menu', { name: 'More actions for locked-local', exact: true })).toBeVisible()
  await audit('per-server-keyring-reason')
  expect(await ax('per-server-keyring-reason')).toContain('Profile keyring is unavailable or locked')
  await page.keyboard.press('Escape')
  await settingsSection('Tools')
  const browser = page.getByRole('region', { name: 'Browser runtime', exact: true })
  await expect(browser).toContainText('unavailable')
  await expect(browser).toContainText('Not ready')
  await expect(browser).toContainText(/next browser request can check availability again/i)
  await audit('browser-next-use-unavailable')
  await settingsSection('Usage, logs and audit')
  const computer = page.getByRole('region', { name: 'Computer use', exact: true })
  await expect(computer).toContainText('No computer-use session is reported.')
  await expect(computer).toContainText('Desktop input is unavailable.')
  await expect(computer.getByRole('button', { name: 'Reconcile', exact: true })).toHaveCount(0)
  await audit('computer-unqualified-envelope')
  expect(await ax('computer-unqualified-envelope')).toContain('Desktop input is unavailable.')
})

test('a notification for a long reply opens it at its start, even before it rendered in this list', async () => {
  await launch()
  const exchange = async (text: string): Promise<void> => {
    await send(text)
    await expect(page.locator('.msg.assistant').filter({ hasText: `Echo: ${text}` })).toHaveCount(1)
  }
  // The long reply sits in the middle: a rebuilt list opens at its top, then jumps to its end, and never shows it.
  for (let n = 1; n <= 16; n++) await exchange(`short opener ${n}`)
  await send('a long reply please')
  const long = page.locator('.msg.assistant').filter({ hasText: 'log line 5000' })
  await expect(long).toHaveCount(1)
  const messageId = (await long.getAttribute('id'))!.slice(2)
  for (let n = 1; n <= 16; n++) await exchange(`short follow-up ${n}`)
  // Leave and come back: the list is rebuilt, and the long reply never renders in it.
  const conversations = page.getByRole('navigation', { name: 'Conversations', exact: true })
  const title = (await conversations.locator('.conv.active').getAttribute('aria-label'))!
  await activate(page.locator('button.new-conversation'))
  await expect(conversations.locator('.conv.active')).toHaveCount(0)
  await activate(conversations.locator('.conv').filter({ hasText: title }))
  await expect(page.locator('.msg.assistant').filter({ hasText: 'Echo: short follow-up 16' })).toBeVisible()
  // The case under test: the reply has only its estimated height here, never its rendered one.
  expect(await long.evaluate((el) => (el as HTMLElement).offsetHeight)).toBeLessThan(200)
  const listed = await page.evaluate(async () => (window as any).odin.listConversations())
  const conversationId = listed.result.items.find((c: { title: string }) => c.title === title).id
  await app.evaluate(({ BrowserWindow }, target) => BrowserWindow.getAllWindows()[0]!.webContents.send('odin:open-conversation', target),
    { conversationId, messageId })
  await expect(long).toHaveClass(/highlight/)
  const top = (): Promise<number> => page.evaluate((id) => {
    const view = document.querySelector('.message-scroll')!.getBoundingClientRect()
    return Math.round(document.getElementById(`m-${id}`)!.getBoundingClientRect().top - view.top)
  }, messageId)
  await expect.poll(top).toBeGreaterThanOrEqual(-2)
  expect(await top()).toBeLessThanOrEqual(2)
})

test('work panel keyboard controls, focus return and target names', async () => {
  await launch()
  await send('slow agent process keyboard work')
  await expect(page.locator('.working')).toBeVisible()
  const workButton = page.locator('.work-toggle')
  await activate(workButton)
  await expect(page.getByRole('button', { name: 'Refresh work', exact: true })).toBeFocused()
  await audit('work-open')
  await activate(page.locator('.work-tabs button').last())
  await activate(page.getByRole('button', { name: 'Stop process: tail -f build.log', exact: true }))
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await activate(page.locator('.work-tabs button').first())
  await activate(page.getByRole('button', { name: 'Inspect agent: Research agent' }))
  await activate(page.getByRole('button', { name: 'Stop agent: Research agent', exact: true }))
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await ax('work-stopped')
  await activate(page.getByRole('button', { name: 'Back to agents' }))
  await page.keyboard.press('Escape')
  await expect(workButton).toBeFocused()
  await expect(page.locator('.work-panel')).toHaveCount(0)
  await page.keyboard.press('Control+,')
  await settingsSection('Work')
  const openConversation = page.locator('.settings-body .work-link').first()
  await activate(openConversation)
  await expect(page.getByRole('region', { name: 'Conversation history', exact: true })).toBeFocused()
  await expect(page.locator('.work-panel')).toHaveCount(0)
})

/** Every control Tab reaches is the topmost element at its own centre: nothing focusable is under another surface. */
async function tabThrough(steps: number): Promise<Set<string>> {
  const visited = new Set<string>()
  for (let n = 0; n < steps; n++) {
    await page.keyboard.press('Tab')
    const stop = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null
      if (!el || el === document.body) return null
      const box = el.getBoundingClientRect()
      const top = box.width && box.height ? document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) : el
      const name = `${el.tagName} ${el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 40)}`
      return { name, covered: !!top && top !== el && !el.contains(top), area: el.closest('.work-panel') ? 'work' : el.closest('main.main') ? 'chat' : 'elsewhere' }
    })
    if (!stop) continue
    expect(stop.covered, `a focused control is covered by another element: ${stop.name}`).toBe(false)
    visited.add(stop.area)
  }
  return visited
}

async function resizeTo(width: number, height: number): Promise<void> {
  await app.evaluate(({ BrowserWindow }, size) => BrowserWindow.getAllWindows()[0]!.setContentSize(size[0]!, size[1]!), [width, height])
  await expect.poll(() => page.evaluate(() => window.innerWidth)).toBe(width)
}

test('smaller window: the chat list makes room for Work and comes back after it', async () => {
  await launch()
  await resizeTo(900, 720)
  const workButton = page.locator('.work-toggle')
  const list = page.locator('.sidebar')
  await expect(list).toBeVisible()
  await activate(workButton)
  await expect(page.getByRole('button', { name: 'Refresh work', exact: true })).toBeFocused()
  await expect(list).toBeHidden()
  const message = page.getByRole('textbox', { name: 'Message', exact: true })
  await expect(message).toBeVisible()
  const work = (await page.locator('.work-panel').boundingBox())!
  const chat = (await page.locator('main.main').boundingBox())!
  expect(chat.x).toBeLessThanOrEqual(1)
  expect(chat.width).toBeGreaterThan(400)
  expect(work.x).toBeGreaterThanOrEqual(chat.x + chat.width - 1)
  expect(work.height).toBeGreaterThan(600)
  expect(await tabThrough(40)).toEqual(new Set(['work', 'chat']))
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await audit('work-beside-chat')
  await page.locator('.work-panel').getByRole('button', { name: 'Close work', exact: true }).focus()
  await page.keyboard.press('Escape')
  await expect(page.locator('.work-panel')).toHaveCount(0)
  await expect(list).toBeVisible()
  await expect(workButton).toBeFocused()
  // Opening the list while Work is open trades places with it.
  await activate(workButton)
  await expect(list).toBeHidden()
  await activate(page.getByRole('button', { name: 'Open sidebar', exact: true }))
  await expect(list).toBeVisible()
  await expect(page.locator('.work-panel')).toHaveCount(0)
})

test('narrow window: Work covers the chat as a dialog and keeps the keyboard inside', async () => {
  await launch()
  await resizeTo(720, 720)
  await activate(page.getByRole('button', { name: 'Open sidebar', exact: true }))
  await activate(page.locator('.work-toggle'))
  const dialog = page.getByRole('dialog', { name: 'Work', exact: true })
  await expect(dialog).toBeVisible()
  await expect(dialog).toHaveAttribute('aria-modal', 'true')
  await expect(page.getByRole('button', { name: 'Refresh work', exact: true })).toBeFocused()
  const box = (await dialog.boundingBox())!
  expect([box.x, box.y, box.width, box.height].map(Math.round)).toEqual([0, 0, 720, 720])
  expect(await tabThrough(20)).toEqual(new Set(['work']))
  await page.keyboard.press('Shift+Tab')
  expect(await page.evaluate(() => !!document.activeElement?.closest('.work-panel'))).toBe(true)
  await audit('work-narrow')
  await page.keyboard.press('Escape')
  await expect(page.locator('.work-panel')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Open sidebar', exact: true })).toBeFocused()
  await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible()
})

test('keyboard and accessibility tree preserve honest unknown work outcomes and steer boundaries', async () => {
  await launch(false, 'work-settlement')
  await activate(page.locator('.work-toggle'))
  await activate(page.getByRole('button', { name: 'Inspect agent: Unknown release audit' }))
  const row = page.locator('.agent-thread')
  await expect(row).toContainText('The outcome is not confirmed.')
  await expect(row).not.toContainText(/Settlement|Resource release|unproven/)
  await audit('work-unknown-settlement')
  const tree = await ax('work-unknown-settlement')
  expect(tree).toContain('The outcome is not confirmed.')
  expect(tree).not.toMatch(/Settlement|Work settlement|Resource release|unproven/)
  await expect(row.getByRole('textbox')).toHaveCount(0)
  await activate(page.getByRole('button', { name: 'Back to agents' }))
  await send('start a structured agent')
  await activate(page.getByRole('button', { name: 'Inspect agent: Research agent' }))
  const input = row.getByRole('textbox', { name: 'Steer agent: Research agent', exact: true })
  await input.focus()
  await expect(input).toBeFocused()
  await page.keyboard.insertText('Do not infer that resources were released.')
  await expect(input).toHaveValue('Do not infer that resources were released.')
  await expect(row.getByRole('button', { name: 'Send steer to agent: Research agent', exact: true })).toHaveAttribute('aria-disabled', 'false')
  await audit('work-steer-form')
  const steerTree = await ax('work-steer-form')
  expect(steerTree).toContain('The agent reads this at its next step.')
  expect(steerTree).not.toMatch(/Queued is not consumed|Unknown outcomes are not retried/)
})

test('rejected assistant drafts never enter DOM or real AX tree, structural announcements remain quiet', async () => {
  await launch(false, 'privacy')
  await page.evaluate(() => {
    (window as any).a11yAnnouncements = []
    new MutationObserver(() => (window as any).a11yAnnouncements.push(document.querySelector('.chat-announcement')?.textContent))
      .observe(document.querySelector('.chat-announcement')!, { childList: true, subtree: true, characterData: true })
  })
  await send('slow privacy keyboard task')
  await expect(page.locator('.working')).toBeVisible()
  expect(await page.locator('body').textContent()).not.toContain('UNPUBLISHED_REJECTED_A11Y_DRAFT')
  expect(await ax('rejected-draft-working')).not.toContain('UNPUBLISHED_REJECTED_A11Y_DRAFT')
  await send('private steer content')
  await expect(page.locator('.steer-message')).toContainText('private steer content')
  await expect(page.locator('.steer-state')).toHaveCount(0)
  await activate(page.getByRole('button', { name: 'Stop the current task', exact: true }))
  await expect(page.locator('.working')).toHaveCount(0)
  await send('committed privacy keyboard result')
  await expect(page.locator('.msg.assistant')).toContainText('committed privacy keyboard result')
  const tree = await ax('privacy-completed')
  expect(tree).not.toContain('UNPUBLISHED_REJECTED_A11Y_DRAFT')
  expect(tree).toContain('committed privacy keyboard result')
  const announcements = await page.evaluate(() => (window as any).a11yAnnouncements as string[])
  expect(announcements.join('\n')).toContain('Odin is working')
  expect(announcements.join('\n')).toContain('Steer added to Odin’s context')
  expect(announcements.join('\n')).toContain('Task completed')
  expect(announcements.join('\n')).not.toContain('private steer content')
  expect(announcements.join('\n')).not.toContain('echo')
  await test.info().attach('structural-announcements', { body: JSON.stringify(announcements), contentType: 'application/json' })
})

test('delayed history pagination and search retain focused controls and the current message', async () => {
  await launch(false, 'history')
  await expect(page.locator('.msg.assistant')).not.toHaveCount(0)
  const older = page.getByRole('button', { name: 'Load older messages', exact: true })
  await activate(older)
  const olderButton = page.locator('.older button')
  await expect(olderButton).toHaveAttribute('aria-disabled', 'true')
  await expect(olderButton).toBeFocused()
  await expect(page.locator('.msg.assistant')).toHaveCount(130)
  await expect(olderButton).toBeFocused()
  const historyTree = await ax('all-history-offscreen')
  expect(historyTree).toContain('History anchor 0')
  expect(historyTree).toContain('History anchor 129')
  await page.keyboard.press('Control+Shift+f')
  const search = page.getByRole('searchbox', { name: 'Search all conversations', exact: true })
  await expect(search).toBeFocused()
  await page.keyboard.insertText('History anchor 110')
  await page.keyboard.press('Enter')
  await expect(page.locator('.hit')).toHaveCount(1)
  await activate(page.locator('.hit'))
  await expect(page.locator('#m-history-110')).toBeFocused()
  // Opening a hit closes the search. It opens again on top of the message that was found.
  await expect(search).toHaveCount(0)
  await page.keyboard.press('Control+Shift+f')
  await expect(search).toBeFocused()
  await page.keyboard.insertText('History anchor 110')
  await page.keyboard.press('Enter')
  await expect(page.locator('.search-note').first()).toContainText('Searching')
  await expect(page.locator('#m-history-110')).toBeVisible()
  await expect(search).toBeFocused()
  expect(await ax('delayed-search')).toContain('History anchor 110')
  await audit('history-search-loading')
})

test('keyboard command suggestions and retained tool output', async () => {
  await launch()
  const box = page.getByRole('textbox', { name: 'Message', exact: true })
  await typeField(box, '/')
  await page.keyboard.press('End')
  await expect(box).toHaveAttribute('aria-activedescendant', /command-option-/)
  await page.keyboard.press('Home')
  await page.keyboard.press('ArrowDown')
  await audit('command-palette')
  const palette = await ax('command-palette')
  expect(palette).toContain('listbox')
  await page.keyboard.press('Escape')
  await expect(box).toHaveValue('/')
  await expect(page.getByRole('listbox')).toHaveCount(0)
  await typeField(box, '/sta')
  await page.keyboard.press('Tab')
  await expect(box).toHaveValue('/status ')
  await page.keyboard.press('Tab')
  await expect(box).not.toBeFocused()
  await tabTo(box)
  await page.keyboard.press('Shift+Tab')
  await expect(box).not.toBeFocused()
  await send('keyboard tool output detail')
  await expect(page.locator('.msg.assistant')).toContainText('keyboard tool output detail')
  await activate(page.locator('.activity-turn .tools-toggle'))
  await activate(page.locator('.activity-turn .tool-row'))
  await expect(page.locator('.tool-detail')).toContainText('Arguments')
  await audit('tool-detail')
  await activate(page.getByRole('button', { name: 'Show full output for echo', exact: true }))
  await expect(page.locator('.tool-detail')).toContainText('Full output')
  await audit('tool-output')
})

test('search final paging and replaced focused hit keep owned focus', async () => {
  await launch(false, 'history')
  await page.keyboard.press('Control+Shift+f')
  const search = page.getByRole('searchbox', { name: 'Search all conversations', exact: true })
  await page.keyboard.insertText('History anchor 1')
  await page.keyboard.press('Enter')
  await expect(page.locator('.hit')).toHaveCount(20)
  await activate(page.getByRole('button', { name: 'More results', exact: true }))
  await expect(page.locator('.hit')).toHaveCount(40)
  await activate(page.getByRole('button', { name: 'More results', exact: true }))
  await expect(page.getByRole('button', { name: 'More results', exact: true })).toHaveCount(0)
  await expect(page.locator('.hit').nth(40)).toBeFocused()
  // Start a replacement, then navigate to the old hit before the delayed response. No scripted focus.
  await tabTo(search, true)
  await page.keyboard.press('Control+a')
  await page.keyboard.insertText('History anchor 0')
  await page.keyboard.press('Enter')
  await tabTo(page.locator('.hit').first())
  await expect(page.locator('.hit')).toHaveCount(1)
  await expect(search).toBeFocused()
  await audit('replaced-search-result')
})
