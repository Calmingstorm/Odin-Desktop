// Odin Desktop: app main process.
//
// Odin runs while the app runs (D3). Closing the window keeps Odin working in the tray; Exit (tray, window menu,
// Ctrl+Q, or the launcher's "Exit Odin" action) shuts Odin down in order and then quits the app.
import { randomUUID } from 'node:crypto'
import { readFileSync, readlinkSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { BrowserWindow, Menu, Notification, app, clipboard, dialog, ipcMain, nativeTheme, powerMonitor, screen, shell, systemPreferences } from 'electron'
import { IPC, type AppState, type Appearance, type CoreEvent, type LinkState, type NotificationSettings, type Settings, type ViewPreferences } from '../shared/api'
import { AppearanceController, loadAppearance } from './appearance'
import { ArtifactStore, safeFileName } from './artifacts'
import { AttachmentManager, type AttachmentLimits } from './attachments'
import { Broker } from './broker'
import { coreCommand, type CoreLaunch } from './core-command'
import { CoreSupervisor } from './core-supervisor'
import { DisplayProfileStore } from './display-profile'
import { DraftStore } from './drafts'
import { registerIpc } from './ipc'
import { armMicrophone, disarmMicrophone } from './microphone'
import { DeviceLoginBoundary } from './device-login'
import { decideSecondInstance, decideWindowClose, EarlyRequests, parseLaunchFlags, showWhenReady, StartVisibility, type LifecycleState } from './lifecycle'
import { ConversationIndex, Notifier, loadSettings, mergeSettings, setMuted, type NotificationIntent } from './notifications'
import { currentPlatform } from './platform'
import { StartRefused } from './package-ownership'
import { realCoreSmoke } from './real-core-smoke'
import { ReleaseNoticeService } from './release-notice'
import { onboardingSmoke } from './onboarding-smoke'
import { windowsRealCoreSmoke, windowsSmokeRoot } from './windows-smoke'
import { hardenedWebPreferences, installGuards, registerAppScheme, serveAppScheme } from './security'
import { APP_ORIGIN } from './security-policy'
import { applicationMenu, isExitShortcut } from './app-menu'
import { OdinTray, detectTray } from './tray'
import { boundedShutdown, CleanupJournal, resourceCleanupSource, shutdownTurn, stopKeepingReceipts } from './shutdown'
import { showNativeNotification } from './native-notifications'
import { configureIdentity } from './identity'
import { loadViewPreferences } from './view-preferences'
import { WindowStateController, loadWindowState, objectRecord, restoreWindowState, windowBackend, type WindowState, type WindowBackend } from './window-state'

// The OS-specific pieces (profile paths, start at login, package ownership, session end), chosen once.
const platform = currentPlatform()

// Whether the installed app may start at all (Windows refuses an elevated token), before identity, the
// single-instance lock or any profile write.
const startRefusal = app.isPackaged ? (platform.startRefusal?.() ?? null) : null
if (!startRefusal) configureIdentity(app)
registerAppScheme()

const flags = parseLaunchFlags(process.argv)

if (startRefusal) {
  // Shown before readiness: nothing was opened, locked or written.
  dialog.showErrorBox('Odin didn\'t start', startRefusal)
  app.exit(1)
} else if (!app.requestSingleInstanceLock()) {
  // Another Odin is running: it receives our argv through 'second-instance' (focus, or exit for --exit).
  app.quit()
} else if (flags.exit) {
  // No running app: Exit is a no-op, before profile/core construction.
  app.quit()
} else {
  // Opens and Exits asked for while a packaged start still checks ownership; run() replays them.
  const early = new EarlyRequests(app)
  if (app.isPackaged) {
    void (async () => {
      let guardian: Awaited<ReturnType<typeof platform.acquirePackagedApp>> | undefined
      try {
        guardian = await platform.acquirePackagedApp(platform.profilePaths(), process.resourcesPath, process.env)
        platform.inspectPackagedState(platform.profilePaths(), process.resourcesPath, process.env)
        await platform.admitPackagedApp(guardian)
        // Keep stdin open through real process exit. EOF plus fresh cleanup
        // receipts releases the guardian, not a pre-exit event or bare PID.
        guardian.once('exit', () => app.exit(1))
        run(early)
      } catch (error) {
        guardian?.stdin.end()
        await app.whenReady()
        dialog.showErrorBox(error instanceof StartRefused ? 'Odin didn\'t start' : 'Odin ownership unavailable',
          (error as Error).message)
        app.exit(1)
      }
    })()
  } else {
    run(early)
  }
}

/** How long an Exit asked for during a packaged start waits for the core it started to become ready. */
const DEFERRED_EXIT_CORE_WAIT_MS = 60_000

function run(early: EarlyRequests): void {
  const paths = platform.profilePaths()
  platform.ensureProfileDirs(paths)
  platform.ensureToken(paths)

  const appStateFile = paths.appStatePath
  // Separate app-owned evidence from the engine's identity-checked bootstrap profile.
  const cleanupPath = join(paths.configDir, '..', `${paths.profileId}-cleanup-state.json`)
  const cleanup = new CleanupJournal(cleanupPath)
  cleanup.begin()
  const persisted = readPersisted(appStateFile)
  const lifecycle: LifecycleState = {
    quitting: false,
    trayAvailable: false,
    noTrayNoticeShown: persisted.noTrayNoticeShown === true
  }
  let notificationSettings = loadSettings(persisted.notifications)
  const savedAppearance = loadAppearance(persisted.appearance)
  let setupReminderHidden = persisted.setupReminderHidden === true
  let viewPreferences = loadViewPreferences(persisted.viewPreferences)
  let savedWindowState = loadWindowState(persisted.windowState)
  let windowState: WindowStateController | null = null
  let backend: WindowBackend = 'unknown'
  let resolvedOzonePlatform = ''
  // Applied to the native theme once the app is ready, before the window is created.
  let appearance: AppearanceController | null = null
  const currentAppearance = (): Appearance => appearance?.appearance ?? savedAppearance
  const savePersisted = (views = viewPreferences): boolean =>
    writePersisted(appStateFile, { ...persisted, noTrayNoticeShown: lifecycle.noTrayNoticeShown, notifications: notificationSettings,
      appearance: currentAppearance(), setupReminderHidden, viewPreferences: views, windowState: windowState?.snapshot() ?? savedWindowState })

  const resources = join(app.getAppPath(), 'resources')
  const iconPath = join(resources, 'icon.png')
  const trayIconPath = join(resources, platform.trayIcon ?? 'tray.png')
  const preloadPath = join(__dirname, '../preload/index.js')
  const rendererDir = join(__dirname, '../renderer')

  let win: BrowserWindow | null = null
  let tray: OdinTray | null = null
  let supervisorLink: LinkState | null = null
  const visibility = new StartVisibility(flags.hidden)
  let maximizeOnFirstShow = false
  let notificationRouteReady = false
  let pendingNotificationTarget: { conversationId: string; messageId: string } | null = null
  const drainNotificationTarget = (): void => {
    if (!notificationRouteReady || !win || !pendingNotificationTarget || lifecycle.quitting) return
    win.webContents.send(IPC.openConversation, pendingNotificationTarget)
    pendingNotificationTarget = null
  }

  let launch: CoreLaunch
  try {
    launch = coreCommand(paths, {
      packaged: app.isPackaged,
      resourcesPath: process.resourcesPath,
      appPath: app.getAppPath(),
      env: process.env
    })
  } catch (error) {
    void app.whenReady().then(() => {
      dialog.showErrorBox('Odin core unavailable', (error as Error).message)
      app.exit(1)
    })
    return
  }
  const supervisor = new CoreSupervisor({ ...launch, logFile: join(paths.logDir, 'core.log'),
    // A ready core's unexpected loss cannot prove effect/input cleanup. Do not replace it automatically.
    restartAllowed: () => broker.coreInstanceId === null })
  const broker = new Broker({
    socketPath: paths.socketPath,
    readToken: () => readFileSync(paths.tokenPath, 'utf8').trim(),
    profileId: paths.profileId,
    clientVersion: app.getVersion()
  })
  const coreRequest = broker.request.bind(broker)
  broker.request = (method, params, id) => lifecycle.quitting
    ? Promise.resolve({ ok: false, error: { code: 'busy', message: 'Odin is exiting' } })
    : coreRequest(method, params, id)

  // Titles and unread counts for notifications and the tray. Cosmetic: the window keeps the authoritative view.
  const conversations = new ConversationIndex()
  const refreshTray = (): void => tray?.setTooltip(conversations.tooltip())
  const listConversations = (): void => {
    void broker.request('conversations.list').then((listed) => {
      if (!listed.ok) return
      const { items, watermark } = listed.result as { items: Array<{ id: string; title: string; unread: number }>; watermark: string }
      conversations.reset(items, Number(watermark) || 0)
      refreshTray()
    })
  }
  const liveNotifications = new Set<Notification>()
  const notificationAcks: Array<Record<string, unknown>> = []
  const notifier = new Notifier({
    settings: () => notificationSettings,
    windowFocused: () => Boolean(win?.isVisible() && win.isFocused()),
    titleOf: (id) => conversations.titleOf(id),
    show: (notification) => showNativeNotification(notification, liveNotifications, iconPath),
    open: (id, messageId) => {
      pendingNotificationTarget = { conversationId: id, messageId }
      showWindow()
      drainNotificationTarget()
    },
    ack: (dedupeKey, outcome) => {
      const id = randomUUID()
      void broker.request('notifications.ack', { dedupe_key: dedupeKey, outcome }, id).then((settled) => {
        if (process.env.ODIN_APP_E2E === '1') notificationAcks.push({ dedupeKey, outcome, id, settled })
      })
    },
    now: () => new Date()
  })
  const onCoreEvent = (event: CoreEvent): void => {
    const p = event.payload
    switch (event.type) {
      case 'notification.intent':
        void notifier.handle(p as unknown as NotificationIntent, new Date(event.at))
        return
      case 'conversation.created':
      case 'conversation.updated':
        conversations.upsert(p.conversation as { id: string; title: string; unread: number }, event.seq)
        refreshTray()
        return
      case 'artifact.unavailable':
        // A file the core no longer has leaves the private cache too.
        void artifacts.forget(String(p.ref))
        return
      case 'conversation.deleted': {
        const id = String(p.conversation_id)
        conversations.remove(id, event.seq)
        drafts.forget(id)
        if (notificationSettings.muted.includes(id)) {
          notificationSettings = setMuted(notificationSettings, id, false)
          savePersisted()
        }
        refreshTray()
      }
    }
  }

  const drafts = new DraftStore(join(paths.dataDir, 'drafts.json'))
  const displayProfile = new DisplayProfileStore(join(paths.configDir, 'display-profile'))
  const deviceLogin = new DeviceLoginBoundary()
  // Until the core announces its own limits. A chunk stays well inside one frame after base64.
  let limits: AttachmentLimits = { attachment_bytes: 25 * 1024 * 1024, chunk_bytes: 512 * 1024 }
  const attachments = new AttachmentManager(broker, () => limits)
  attachments.on('progress', (progress) => win?.webContents.send(IPC.attachmentProgress, progress))
  const artifacts = new ArtifactStore(broker, paths.cacheDir, () => limits.chunk_bytes, {
    openPath: (path) => shell.openPath(path),
    showItemInFolder: (path) => shell.showItemInFolder(path)
  })
  broker.on('welcome', () => {
    listConversations()
    void broker.request('status.get').then((status) => {
      const resourceCleanup = status.ok
        ? (status.result as { resource_cleanup?: { reconciliation_required?: boolean; previous_unknown?: unknown;
          previous_unknown_count?: number; state?: string; resources?: unknown } }).resource_cleanup
        : undefined
      if (resourceCleanup?.reconciliation_required) {
        // Archive app presentation, not core uncertainty/quarantine. Repeated
        // reports of this exact receipt stay quiet; new evidence/count warns anew.
        const source = resourceCleanupSource({
          previous: resourceCleanup.previous_unknown, count: resourceCleanup.previous_unknown_count,
          current: resourceCleanup.state === 'unknown' ? resourceCleanup.resources : undefined
        })
        cleanup.markUnknown('The core reports unresolved resource cleanup from a previous lifetime. Effects are not undone; native resources require reconciliation. No work is replayed.', source)
        publishAppState()
      }
      const announced = status.ok ? (status.result as { limits?: Partial<AttachmentLimits> }).limits : undefined
      if (announced?.attachment_bytes && announced.chunk_bytes) {
        limits = { attachment_bytes: announced.attachment_bytes, chunk_bytes: Math.min(announced.chunk_bytes, 2 * 1024 * 1024) }
      }
    })
  })

  // Where the platform describes a refused link (Windows' sealed session), the window says why until it connects.
  let linkProblem: string | null = null
  broker.on('protocol-error', (reason: string) => {
    linkProblem = platform.describeLinkRefusal?.(reason) ?? null
    if (linkProblem) publishAppState()
  })
  const appState = (): AppState => {
    const link = supervisorLink ?? broker.linkState
    if (link === 'ready') linkProblem = null
    return {
      appVersion: app.getVersion(),
      link,
      coreInstanceId: broker.coreInstanceId,
      noTray: !lifecycle.trayAvailable,
      unreceipted: broker.unreceiptedCount,
      cleanupWarning: cleanup.notice,
      ...(linkProblem ? { linkProblem } : {})
    }
  }

  const publishAppState = (): void => {
    const state = appState()
    win?.webContents.send(IPC.appState, state)
    tray?.setStatus(statusLabel(state.link))
  }

  broker.on('state', () => {
    // Existing pending receipts may settle, but Exit must never reconnect/re-send uncertain commands.
    if (lifecycle.quitting && broker.linkState !== 'ready') broker.close()
    publishAppState()
  })
  // A new incarnation rebuilds the cosmetic index. The Broker retains the
  // profile's durable sequence/cursor across core restarts.
  broker.on('core-changed', () => conversations.restart())
  broker.on('event', (event) => {
    win?.webContents.send(IPC.event, event)
    onCoreEvent(event)
  })
  broker.on('receipt', (receipt) => {
    win?.webContents.send(IPC.receipt, deviceLogin.receipt(receipt, broker.coreInstanceId))
    publishAppState()
  })
  // The interval since our cursor is unknown: the window rebuilds every view from fresh snapshots.
  broker.on('reset', (reset) => {
    win?.webContents.send(IPC.reset, reset)
    listConversations()
  })

  supervisor.on('restarting', () => {
    cleanup.markUnknown('Core stopped unexpectedly. Cleanup unknown; replacement must acquire the real profile lock. No work is replayed.')
    supervisorLink = 'core-restarting'
    publishAppState()
  })
  supervisor.on('started', () => {
    supervisorLink = null
    publishAppState()
  })
  supervisor.on('failed', () => {
    cleanup.markUnknown('Core stopped unexpectedly or could not start. Cleanup unknown; no work is replayed.')
    supervisorLink = 'core-failed'
    publishAppState()
  })

  // A packaged app's lifetime is admitted before this runs. An Exit asked for while startup still runs waits, at most
  // a minute from the request: startup starts the core, the core becomes ready (or fails), and the ordinary Exit then
  // ends the lifetime with the core's cleanup evidence. Ended before the core starts, the admitted lifetime would stay
  // unconfirmed and the next install would ask for a restart; a cold first start can also outlast Exit's own
  // readiness wait. If startup settles without starting the core, the Exit runs at once. While an Exit waits, nothing
  // shows the window. Unpackaged runs admit no lifetime and exit at once, as before.
  let starting = app.isPackaged
  let coreStarted = false
  let deferredExit: number | null = null
  let deferredExitTimer: ReturnType<typeof setTimeout> | undefined

  const showWindow = (): void => {
    if (lifecycle.quitting || deferredExit !== null) return
    visibility.request()
    if (!win) return
    if (win.webContents.isCrashed()) void win.loadURL(`${APP_ORIGIN}/index.html`)
    if (win.isMinimized()) win.restore()
    // A hidden start kept the saved maximized state for this first show; maximize() shows the window as well.
    if (maximizeOnFirstShow) { maximizeOnFirstShow = false; win.maximize() }
    win.show()
    win.focus()
  }

  const settings = (): Settings => ({ autostart: platform.isAutostartEnabled(undefined, launchCommand()),
    ...(platform.autostartUnavailable ? { autostartUnavailable: platform.autostartUnavailable } : {}),
    notifications: notificationSettings, appearance: currentAppearance() })

  const shutdown = boundedShutdown({
    stopAdmission: () => { lifecycle.quitting = true; broker.quiesce(); tray?.setStatus('Stopping Odin…') },
    // Drafts remain a correctness boundary. Cosmetic UI writes do not manufacture cleanup uncertainty.
    persist: () => { drafts.flush(); windowState?.flush(); savePersisted() },
    // Its own bound starts once the requests sent before Exit have settled (shutdownTurn), not while they're answered.
    readyForShutdown: () => shutdownTurn(broker),
    requestShutdown: async () => (await coreRequest('runtime.shutdown', { reason: 'exit' })).ok,
    // No reconnect or command reconciliation during Exit (the broker is quiesced); its connection stays open while the
    // core stops, so a late shutdown receipt still lands.
    stopCore: () => stopKeepingReceipts(() => supervisor.stop(), broker),
    unreceipted: () => broker.unreceiptedCount,
    finish: (record) => cleanup.finish(record),
    release: () => {
      windowState?.dispose()
      screen.removeListener('display-removed', repairWindow)
      screen.removeListener('display-metrics-changed', displayMetricsChanged)
      sessionMonitor?.close()
      logoutHook?.remove()
      for (const os of liveNotifications) os.close()
      liveNotifications.clear()
      tray?.destroy()
      tray = null
    },
    exit: (code) => app.exit(code)
  })
  const exitOdin = async (code = 0): Promise<void> => {
    if (starting) {
      if (deferredExit === null) {
        deferredExit = code
        deferredExitTimer = setTimeout(runDeferredExit, DEFERRED_EXIT_CORE_WAIT_MS)
      }
      return
    }
    await shutdown(code)
  }
  const coreStateChanged = (state: string): void => { if (state === 'ready') runDeferredExit() }
  function runDeferredExit(): void {
    if (!starting || deferredExit === null) return
    starting = false
    clearTimeout(deferredExitTimer)
    broker.off('state', coreStateChanged)
    supervisor.off('failed', runDeferredExit)
    void exitOdin(deferredExit)
  }
  const sessionMonitor = platform.startSessionMonitor(launch, () => { void exitOdin() })
  const logoutHook = platform.installLogoutHook(launchCommand())

  // Main-only hooks; not exposed through IPC/preload. The E2E runner enforces isolation before launch.
  if (!app.isPackaged && process.env.ODIN_APP_E2E === '1'
    && process.getuid?.() !== 0 && process.env.ODIN_REAL_CORE_ROOT
    && process.env.HOME === process.env.ODIN_REAL_CORE_ROOT
    && process.env.ODIN_REAL_CORE_OUTER_PID_NS
    && readlinkSync('/proc/self/ns/pid') !== process.env.ODIN_REAL_CORE_OUTER_PID_NS
    && /^:\d+$/.test(process.env.DISPLAY ?? '') && process.env.DBUS_SESSION_BUS_ADDRESS) {
    Object.assign(globalThis, { __odinE2E: {
      snapshot: () => ({ pid: process.pid, corePid: supervisor.pid, coreState: supervisor.current,
        appState: appState(), visible: win?.isVisible() ?? false, windowId: win?.id,
        rendererPid: win?.webContents.getOSProcessId(), noTrayNoticeShown: lifecycle.noTrayNoticeShown,
        cleanupUnknown: cleanup.warning, cleanupPath, paths, cursor: broker.cursor }),
      request: (method: string, params?: Record<string, unknown>, id?: string) => broker.request(method, params, id),
      notification: (intent: NotificationIntent, emittedAt: string) => notifier.handle(intent, new Date(emittedAt)),
      notificationAcks,
      close: () => win?.close(), show: showWindow,
      windowSnapshot: () => ({ backend, resolvedOzonePlatform, bounds: win?.getBounds(),
        normalBounds: win?.getNormalBounds(), maximized: win?.isMaximized(), minimized: win?.isMinimized(),
        fullscreen: win?.isFullScreen(), persisted: windowState?.snapshot() }),
      windowBounds: (bounds: Electron.Rectangle) => win?.setBounds(bounds),
      windowMode: (mode: string) => {
        if (mode === 'maximize') win?.maximize()
        else if (mode === 'unmaximize') win?.unmaximize()
        else if (mode === 'minimize') win?.minimize()
        else if (mode === 'restore') win?.restore()
        else if (mode === 'fullscreen') win?.setFullScreen(true)
        else if (mode === 'normal') win?.setFullScreen(false)
      },
      rendererCrash: () => win?.webContents.forcefullyCrashRenderer(),
      exit: () => { void exitOdin() }
    } })
  }

  app.on('second-instance', (_event, argv) => {
    if (decideSecondInstance(argv) === 'exit') void exitOdin()
    else showWindow()
  })
  // macOS: clicking the Dock icon, or opening the running app again, brings the window back.
  app.on('activate', () => showWindow())
  const asked = early.release()
  if (asked === 'exit') void exitOdin()
  else if (asked === 'open') showWindow()

  // Closing every window must never stop Odin (D3); only Exit does.
  app.on('window-all-closed', () => undefined)
  app.on('before-quit', (event) => {
    if (!lifecycle.quitting) {
      event.preventDefault()
      void exitOdin()
    }
  })

  const repairWindow = (): void => windowState?.repair(screen.getAllDisplays(), screen.getPrimaryDisplay().id)
  const displayMetricsChanged = (_event: Electron.Event, _display: Electron.Display, metrics: string[]): void => {
    if (metrics.some((metric) => ['workArea', 'bounds', 'scaleFactor'].includes(metric))) repairWindow()
  }

  void app.whenReady().then(async () => {
    if (lifecycle.quitting) return
    // A login item's start stays hidden, as --hidden does (macOS: the app itself is the login item).
    visibility.ready(platform.openedAtLogin)
    resolvedOzonePlatform = app.commandLine.getSwitchValue('ozone-platform')
    backend = windowBackend(process.platform, resolvedOzonePlatform)
    const theme = new AppearanceController(nativeTheme, savedAppearance, () => { if (!savePersisted()) throw new Error('App preferences could not be persisted') })
    appearance = theme
    // Following the system, the theme can change while Odin runs; the window background follows it.
    nativeTheme.on('updated', () => win?.setBackgroundColor(theme.background()))
    // logind announces a shutdown or reboot before the session is torn down. Holding its
    // delay lock until Exit finishes records an orderly Exit, not an abrupt app loss.
    // Electron 44 asks logind for that lock only if another powerMonitor listener exists
    // when the 'shutdown' one is added; added first, it never arrives (measured in the lab).
    powerMonitor.on('suspend', () => undefined)
    powerMonitor.on('shutdown', (event?: Electron.Event) => {
      event?.preventDefault()
      void exitOdin()
    })
    installGuards()
    serveAppScheme(rendererDir)
    registerIpc({
      getDesktopInfo: () => ({
        appVersion: app.getVersion(),
        electronVersion: process.versions.electron,
        chromiumVersion: process.versions.chrome,
        nodeVersion: process.versions.node,
        platform: process.platform,
        architecture: process.arch,
        license: 'MIT',
        packaged: app.isPackaged
      }),
      openSettingsFolder: () => shell.openPath(paths.configDir),
      // Let the IPC acceptance receipt settle before quiescing or exiting Electron.
      exitOdin: () => { setImmediate(() => { void exitOdin() }) },
      admitting: () => !lifecycle.quitting,
      broker,
      windowId: () => win?.webContents.id ?? null,
      drafts,
      displayProfile,
      attachments,
      armMicrophone: () => armMicrophone({
        platform: process.platform,
        now: Date.now,
        mediaAccess: process.platform === 'darwin'
          ? { status: () => systemPreferences.getMediaAccessStatus('microphone'), ask: () => systemPreferences.askForMediaAccess('microphone') }
          : undefined
      }),
      pickFiles: async () => {
        const chosen = win
          ? await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'], title: 'Attach files' })
          : { canceled: true, filePaths: [] }
        return chosen.canceled ? [] : chosen.filePaths
      },
      artifacts,
      chooseSavePath: async (name) => {
        const chosen = win
          ? await dialog.showSaveDialog(win, {
              defaultPath: join(app.getPath('downloads'), safeFileName(name)),
              title: 'Save file',
              properties: ['showOverwriteConfirmation', 'createDirectory']
            })
          : { canceled: true, filePath: undefined }
        return chosen.canceled || !chosen.filePath ? null : chosen.filePath
      },
      copyText: (text) => clipboard.writeText(text),
      releases: new ReleaseNoticeService(app.getVersion(), (url) => shell.openExternal(url)),
      openVerification: async (url) => { await shell.openExternal(url) },
      deviceLogin,
      mainFrame: () => win?.webContents.mainFrame ?? null,
      getSettings: settings,
      setViewPreference: (key, value) => {
        const next = { ...viewPreferences, [key]: value }
        if (!savePersisted(next)) throw new Error('App preferences could not be persisted')
        viewPreferences = next
      },
      getSetupReminderHidden: () => setupReminderHidden,
      setSetupReminderHidden: (hidden) => {
        const previous = setupReminderHidden
        setupReminderHidden = hidden
        if (!savePersisted()) { setupReminderHidden = previous; throw new Error('App preferences could not be persisted') }
      },
      setAutostart: (enabled) => {
        platform.setAutostart(enabled, launchCommand())
        return settings()
      },
      setNotifications: (change) => {
        const previous = notificationSettings
        notificationSettings = mergeSettings(notificationSettings, change)
        if (!savePersisted()) { notificationSettings = previous; throw new Error('App preferences could not be persisted') }
        return settings()
      },
      setAppearance: (choice) => {
        const previous = theme.appearance
        try { theme.set(choice) }
        catch (error) {
          // A failed durable save is not adoption. Restore both the native choice and
          // controller before returning failure; persistence may still be unavailable.
          try { theme.set(previous) } catch { /* The previous runtime choice is restored before persistence. */ }
          win?.setBackgroundColor(theme.background())
          throw error
        }
        win?.setBackgroundColor(theme.background())
        return settings()
      },
      setConversationMuted: (conversationId, muted) => {
        const previous = notificationSettings
        notificationSettings = setMuted(notificationSettings, conversationId, muted)
        if (!savePersisted()) { notificationSettings = previous; throw new Error('App preferences could not be persisted') }
        return settings()
      },
      appState,
      acknowledgeCleanup: (id) => {
        if (!cleanup.acknowledge(id)) throw new Error('Cleanup notice changed; acknowledge the current notice')
        publishAppState()
        return appState()
      }
    })

    lifecycle.trayAvailable = flags.smokeTest ? false : await detectTray()
    if (lifecycle.quitting) return
    if (lifecycle.trayAvailable) {
      tray = new OdinTray(trayIconPath, { onOpen: showWindow, onExit: () => void exitOdin() })
      refreshTray()
    }

    Menu.setApplicationMenu(Menu.buildFromTemplate(applicationMenu(process.platform, {
      closeWindow: () => win?.close(),
      exit: () => void exitOdin()
    })))

    const restored = restoreWindowState(savedWindowState, screen.getAllDisplays(), screen.getPrimaryDisplay().id, backend)
    savedWindowState = restored.state
    win = new BrowserWindow({
      ...restored.options,
      show: false,
      title: 'Odin',
      icon: iconPath,
      backgroundColor: theme.background(),
      autoHideMenuBar: true,
      webPreferences: hardenedWebPreferences(preloadPath)
    })
    windowState = new WindowStateController(win, restored.state, savePersisted, backend)
    // maximize() also shows a hidden window, so where the platform asks, a hidden start keeps it for the first show.
    // While an Exit waits the window never shows, so it isn't maximized either; its saved state stays maximized.
    if (restored.state.maximized && deferredExit === null) {
      if (!visibility.wanted && platform.maximizeOnFirstShow) maximizeOnFirstShow = true
      else win.maximize()
    }
    screen.on('display-removed', repairWindow)
    screen.on('display-metrics-changed', displayMetricsChanged)
    // A hidden window never keeps the microphone: the recording stops (its take stays as a draft) and nothing is armed.
    win.on('hide', () => {
      disarmMicrophone()
      // A window going away (Exit, a crash) may hide after its page is gone: nothing is recording then, and a send
      // would throw in the main process, where an uncaught error can hold the app open behind an error dialog.
      if (!win || win.isDestroyed() || win.webContents.isDestroyed()) return
      try {
        win.webContents.send(IPC.recordingStop)
      } catch {
        /* the page went away between the check and the send */
      }
    })
    win.on('close', (event) => {
      windowState?.flush()
      const decision = decideWindowClose(lifecycle)
      if (decision.action === 'allow') return
      event.preventDefault()
      win?.hide()
      if (decision.showNoTrayNotice) {
        lifecycle.noTrayNoticeShown = true
        savePersisted()
        void showNativeNotification({
          title: 'Odin is still running',
          body: 'Reopen Odin from your app launcher. To stop Odin, choose Exit Odin in the window menu (Ctrl+Q) or in the launcher’s menu.',
          onClick: showWindow
        }, liveNotifications, iconPath).catch(() => undefined)
      }
    })
    win.webContents.on('did-finish-load', publishAppState)
    // Keep the no-tray Exit accelerator available even while the renderer is loading or unresponsive.
    win.webContents.on('before-input-event', (event, input) => {
      if (isExitShortcut(input, process.platform)) {
        event.preventDefault()
        void exitOdin()
      }
    })
    const fromWindow = (event: Electron.IpcMainEvent): boolean =>
      !!win && !lifecycle.quitting && event.sender === win.webContents
      && event.senderFrame === win.webContents.mainFrame && event.senderFrame.url.startsWith(`${APP_ORIGIN}/`)
    ipcMain.on(IPC.viewPreferences, (event) => {
      // A synchronous preload request must always receive a reply, including on refusal.
      event.returnValue = fromWindow(event) ? viewPreferences : {}
    })
    ipcMain.on(IPC.notificationRouteReady, (event) => {
      if (!fromWindow(event)) return
      notificationRouteReady = true
      drainNotificationTarget()
    })
    win.webContents.on('did-start-navigation', (_event, _url, _inPlace, mainFrame) => {
      if (!mainFrame) return
      notificationRouteReady = false
      // A microphone grant belongs to the page that asked for it.
      disarmMicrophone()
    })
    // The window background already matches the theme, so showing it before the first paint
    // is safe.
    showWhenReady(win, () => visibility.wanted && !lifecycle.quitting && deferredExit === null)
    win.webContents.on('render-process-gone', (_event, details) => {
      notificationRouteReady = false
      disarmMicrophone()
      process.stderr.write(`renderer ended reason=${details.reason}; core remains supervised\n`)
    })
    void win.loadURL(`${APP_ORIGIN}/index.html`)

    supervisor.start()
    coreStarted = true
    broker.connect()
    broker.startEvents()

    const windowsSmoke = windowsSmokeRoot(process.env, process.argv, app.isPackaged, process.platform)
    if (!app.isPackaged && flags.smokeTest && process.env.ODIN_SMOKE_ONBOARDING) {
      void onboardingSmoke(win, broker, process.env.ODIN_SMOKE_OUT ?? '').then(
        () => exitOdin(),
        (error: unknown) => {
          process.stderr.write(`onboarding-smoke: failed: ${String(error)}\n`)
          return exitOdin(1)
        }
      )
    } else if (windowsSmoke) {
      void windowsRealCoreSmoke(win, broker, windowsSmoke, () => supervisor.pid).then(
        () => exitOdin(),
        (error: unknown) => {
          process.stderr.write(`windows-smoke: failed: ${String(error)}\n`)
          return exitOdin(1)
        }
      )
    } else if (flags.smokeTest && process.env.ODIN_SMOKE_REAL_CORE === '1') {
      void realCoreSmoke(win, broker, process.env.ODIN_SMOKE_OUT ?? '').then(
        () => exitOdin(),
        (error: unknown) => {
          process.stderr.write(`real-core-smoke: failed: ${String(error)}\n`)
          return exitOdin(1)
        }
      )
    } else if (flags.smokeTest) runSmokeTest(win, broker, exitOdin)
  }).finally(() => {
    if (!starting) return
    if (deferredExit === null) starting = false
    else if (!coreStarted || broker.linkState === 'ready') runDeferredExit()
    else {
      broker.on('state', coreStateChanged)
      supervisor.on('failed', runDeferredExit)
    }
  })
}

/** The command the autostart entry runs: the AppImage, the packaged binary, or Electron plus this app in development. */
function launchCommand(): string[] {
  if (process.env.APPIMAGE) return [process.env.APPIMAGE]
  // Use the stable lease-bearing launcher, not the raw Electron payload.
  if (app.isPackaged) return [join(process.resourcesPath, '..', 'odin-desktop')]
  return [process.execPath, app.getAppPath()]
}

function statusLabel(link: LinkState): string {
  switch (link) {
    case 'ready':
      return 'Odin is running'
    case 'core-restarting':
      return 'Odin is restarting…'
    case 'core-failed':
      return 'Odin stopped unexpectedly'
    case 'reconnecting':
      return 'Reconnecting…'
    default:
      return 'Starting…'
  }
}

interface PersistedState extends Record<string, unknown> {
  noTrayNoticeShown: boolean
  notifications: NotificationSettings
  appearance: Appearance
  setupReminderHidden: boolean
  viewPreferences: ViewPreferences
  windowState: WindowState | null
}

function readPersisted(path: string): Record<string, unknown> {
  try {
    return objectRecord(JSON.parse(readFileSync(path, 'utf8')))
  } catch {
    return {}
  }
}

/** Writes the whole state every time, so saving one setting never drops another. */
function writePersisted(path: string, state: PersistedState): boolean {
  try {
    const temporary = `${path}.tmp`
    // Never follow a stale link or reuse an old file's permissions.
    rmSync(temporary, { force: true })
    writeFileSync(temporary, JSON.stringify(state), { mode: 0o600, flag: 'wx' })
    renameSync(temporary, path)
    return true
  } catch {
    // Lifecycle UI writes are best effort; explicit setters still report save failure.
    return false
  }
}

/**
 * Development smoke test, run in an isolated virtual display (xvfb), never on a real desktop: waits until the core
 * handshake completes and the page has rendered, saves a screenshot, then exits through the normal Exit path.
 */
function runSmokeTest(win: BrowserWindow, broker: Broker, exitOdin: () => Promise<void>): void {
  const out = process.env.ODIN_SMOKE_OUT
  const deadline = setTimeout(() => {
    process.stderr.write('smoke: timed out\n')
    app.exit(1)
  }, 45_000)
  const capture = (): void => {
    void exchange().then(() => setTimeout(async () => {
      const image = await win.webContents.capturePage()
      if (out) writeFileSync(out, image.toPNG())
      if (out && process.env.ODIN_SMOKE_SHOTS) {
        try {
          await interfaceShots(win, out, broker)
        } catch (error) {
          process.stderr.write(`smoke: interface shots failed: ${String(error)}\n`)
          app.exit(1)
          return
        }
      }
      process.stdout.write(`smoke: ok link=${broker.linkState} core=${broker.coreInstanceId}\n`)
      clearTimeout(deadline)
      await exitOdin()
    }, 1_500))
  }
  // With ODIN_SMOKE_MESSAGE set, send one message as the user would and wait for the committed reply, so the
  // screenshot shows the full path: submission, tool activity, guarded reply.
  const exchange = async (): Promise<void> => {
    const text = process.env.ODIN_SMOKE_MESSAGE
    await new Promise((resolve) => setTimeout(resolve, 1_500))
    if (!text) return
    const listed = await broker.request('conversations.list')
    const items = listed.ok ? (listed.result as { items: Array<{ id: string }> }).items : []
    const conversationId = items[0]?.id
    if (!conversationId) return
    const done = new Promise<void>((resolve) => {
      const onEvent = (event: { type: string }): void => {
        if (event.type === 'request.completed') {
          broker.off('event', onEvent)
          resolve()
        }
      }
      broker.on('event', onEvent)
    })
    const id = randomUUID()
    await broker.request('submission.send', { client_submission_id: id, conversation_id: conversationId, text }, id)
    await done
  }
  if (broker.linkState === 'ready') capture()
  else broker.once('welcome', capture)
}

/**
 * With ODIN_SMOKE_SHOTS set, the smoke run also opens the search panel, a search result, a conversation menu, the
 * rename dialog and the command menu, and asks for a very long reply, saving a screenshot of each next to the main one
 * so layout can be checked by eye, and printing how quickly the long reply renders. Test tooling only.
 */
async function interfaceShots(win: BrowserWindow, out: string, broker: Broker): Promise<void> {
  const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))
  const run = (script: string): Promise<unknown> =>
    win.webContents.executeJavaScript(script, true).catch((error: unknown) => {
      throw new Error(`${String(error)} (script: ${script.trim().slice(0, 90)})`)
    })
  const shoot = async (name: string): Promise<void> => {
    const image = await win.webContents.capturePage()
    writeFileSync(out.replace(/\.png$/, `-${name}.png`), image.toPNG())
  }
  await run(`document.querySelector('.conv-search').click()`)
  await pause(300)
  await run(`(() => {
    const input = document.querySelector('.search-form input')
    input.value = ${JSON.stringify(process.env.ODIN_SMOKE_SHOTS)}
    input.dispatchEvent(new Event('input'))
    input.form.requestSubmit()
  })()`)
  await pause(700)
  await shoot('search')
  await run(`document.querySelector('.hit').click()`)
  await pause(700)
  await shoot('jump')
  await run(`document.querySelector('.jump-banner .ghost')?.click()`) // only when the hit was outside the loaded page
  await pause(300)
  await run(`document.querySelector('.conv-more').click()`)
  await pause(300)
  await shoot('menu')
  await run(`document.querySelector('.menu button').click()`)
  await pause(300)
  await shoot('dialog')
  await run(`document.querySelector('.dialog .ghost').click()`)
  await run(`(() => {
    const box = document.querySelector('.composer-form textarea')
    box.value = '/'
    box.dispatchEvent(new Event('input'))
  })()`)
  await pause(300)
  await shoot('palette')
  await run(`(() => {
    const box = document.querySelector('.composer-form textarea')
    box.value = ''
    box.dispatchEvent(new Event('input'))
  })()`)
  // Running work, a tool call's details and retained output, and the resume banner.
  const sendAndWait = (text: string, ready: string): Promise<unknown> =>
    run(`(async () => {
      const box = document.querySelector('.composer-form textarea')
      box.value = ${JSON.stringify(text)}
      box.dispatchEvent(new Event('input'))
      box.form.requestSubmit()
      for (let i = 0; i < 250; i++) {
        await new Promise((r) => setTimeout(r, 20))
        if (${ready}) return true
      }
      throw new Error('never ready: ' + ${JSON.stringify(text)})
    })()`)
  await sendAndWait(
    'start an agent and a process, and show the output',
    `[...document.querySelectorAll('.msg.assistant .body')].some((b) => b.textContent.includes('start an agent'))`
  )
  await run(`document.querySelector('.work-toggle').click()`)
  await pause(500)
  await shoot('work')
  await run(`document.querySelector('.work-toggle').click()`)
  await run(`(async () => {
    const toggles = document.querySelectorAll('.activity-turn .tools-toggle')
    toggles[toggles.length - 1].click()
    await new Promise((r) => setTimeout(r, 100))
    const rows = document.querySelectorAll('.activity-turn .tool-row')
    rows[rows.length - 1].click()
    for (let i = 0; i < 100 && !document.querySelector('.tool-output button'); i++) await new Promise((r) => setTimeout(r, 20))
    document.querySelector('.tool-output button').click()
    for (let i = 0; i < 100 && !document.querySelector('.tool-output pre'); i++) await new Promise((r) => setTimeout(r, 20))
    document.querySelector('.tool-detail').scrollIntoView({ block: 'center' })
  })()`)
  await pause(300)
  await shoot('tool')
  await sendAndWait('please interrupt', `document.querySelector('.resume-banner')`)
  await run(`document.querySelector('.resume-banner').scrollIntoView({ block: 'end' })`)
  await pause(300)
  await shoot('resume')
  // The settings menu: General, then Models and providers with the Codex accounts.
  await run(`document.querySelector('.sidebar .settings-toggle').click()`)
  await pause(800)
  await shoot('settings')
  await run(`[...document.querySelectorAll('.settings-nav-item')].find((b) => b.textContent.includes('Models')).click()`)
  await pause(800)
  await shoot('settings-models')
  await run(`document.querySelector('.field-intent').scrollIntoView({ block: 'center' })`)
  await shoot('settings-image')
  const sections: Array<[string, string]> = [
    ['Tools', 'settings-tools'],
    ['Skills', 'settings-skills'],
    ['MCP servers', 'settings-mcp'],
    ['Hosts and trust', 'settings-hosts'],
    ['Scheduled and running work', 'settings-work'],
    ['Personality', 'settings-personality'],
    ['State', 'settings-state'],
    ['Records', 'settings-records']
  ]
  for (const [section, name] of sections) {
    await run(`[...document.querySelectorAll('.settings-nav-item')].find((b) => b.textContent.trim() === ${JSON.stringify(section)}).click()`)
    await pause(800)
    await shoot(name)
  }
  // The schedule form, then the host wizard's first step.
  await run(`[...document.querySelectorAll('.settings-nav-item')].find((b) => b.textContent.trim() === 'Scheduled and running work').click()`)
  await pause(600)
  await run(`[...document.querySelectorAll('.panel-head button')].find((b) => b.textContent.trim() === 'New schedule').click()`)
  await pause(500)
  await run(`document.querySelector('[aria-label="Schedule form"]').scrollIntoView({ block: 'start' })`)
  await shoot('settings-schedule-form')
  await run(`[...document.querySelectorAll('.settings-nav-item')].find((b) => b.textContent.trim() === 'Hosts and trust').click()`)
  await pause(600)
  await run(`[...document.querySelectorAll('.panel-head button')].find((b) => b.textContent.trim() === 'Add host').click()`)
  await pause(500)
  await run(`document.querySelector('[aria-label="Host enrollment"]').scrollIntoView({ block: 'start' })`)
  await shoot('settings-host-wizard')
  await run(`document.querySelector('.settings-nav .back').click()`)
  await pause(300)
  // A very long reply, as a regression signal: how long reopening its conversation takes (fetch, render, paint), and
  // how long narrowing it by a pixel takes to re-lay it out, as a window resize does.
  const timing = await run(`(async () => {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
    const painted = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
    const longReply = () =>
      [...document.querySelectorAll('.msg.assistant .body')].find((b) => b.textContent.includes('log line 5000'))
    const box = document.querySelector('.composer-form textarea')
    box.value = 'a long reply please'
    box.dispatchEvent(new Event('input'))
    box.form.requestSubmit()
    for (let i = 0; i < 500 && !longReply(); i++) await sleep(20)
    if (!longReply()) return 'never rendered'
    await painted()
    const longButton = document.querySelector('.conversations .conv.active')
    document.querySelector('.new-conversation').click()
    await sleep(500)
    const reopened = []
    for (let i = 0; i < 3; i++) {
      ;[...document.querySelectorAll('.conversations .conv')].find((b) => b !== longButton).click()
      await sleep(400)
      if (longReply()) return 'stayed on the page while another conversation was open'
      const t = performance.now()
      longButton.click()
      for (let k = 0; k < 2500 && !longReply(); k++) await sleep(2)
      if (!longReply()) return 'never came back'
      await painted()
      reopened.push((performance.now() - t).toFixed(0))
    }
    const reply = longReply()
    const article = reply.closest('.msg')
    const scroller = document.querySelector('.message-scroll')
    const narrower = article.getBoundingClientRect().width - 1 + 'px'
    const relayouts = []
    for (let i = 0; i < 6; i++) {
      const t = performance.now()
      article.style.maxWidth = i % 2 ? '' : narrower
      void scroller.scrollHeight
      relayouts.push(performance.now() - t)
    }
    article.style.maxWidth = ''
    const relayout = (relayouts.reduce((a, b) => a + b) / relayouts.length).toFixed(1)
    return reply.children.length + ' blocks; reopened in ' + reopened.join('/') + ' ms; relayout ' + relayout + ' ms; ' +
      document.querySelectorAll('.code-copy').length + ' code copy buttons'
  })()`)
  process.stdout.write(`smoke: long reply ${String(timing)}\n`)
  await pause(300)
  await shoot('long')
  // A clicked notification for the open conversation shows the notified message, even after scrolling away from it:
  // highlighted, and from its start when it is taller than the view.
  const listed = await broker.request('conversations.list')
  const openTitle = String(await run(`document.querySelector('.conversations .conv.active .conv-title')?.textContent?.trim() ?? ''`))
  const items = listed.ok ? (listed.result as { items: Array<{ id: string; title: string }> }).items : []
  const latest = items.find((c) => c.title === openTitle)?.id
  if (!latest) throw new Error(`no listed conversation is titled "${openTitle}"`)
  {
    await run(`document.querySelector('.message-scroll').scrollTop = 0`)
    await pause(200)
    const away = Number(await run(`(() => { const s = document.querySelector('.message-scroll'); return Math.round(s.scrollHeight - s.scrollTop - s.clientHeight) })()`))
    if (away < 100) throw new Error(`the conversation is too short to scroll away from its latest message (${away}px)`)
    const messageId = String(await run(`document.querySelector('.msg:last-of-type')?.id?.slice(2) ?? ''`))
    if (!messageId) throw new Error('notification smoke could not identify the latest real message')
    win.webContents.send(IPC.openConversation, { conversationId: latest, messageId })
    await pause(600)
    const placed = JSON.parse(String(await run(`(() => {
      const s = document.querySelector('.message-scroll')
      const m = document.getElementById('m-' + ${JSON.stringify(messageId)})
      if (!s || !m) return JSON.stringify(null)
      const view = s.getBoundingClientRect(), box = m.getBoundingClientRect()
      return JSON.stringify({ top: Math.round(box.top - view.top), view: Math.round(view.height), height: Math.round(box.height),
        highlighted: m.classList.contains('highlight') })
    })()`))) as { top: number; view: number; height: number; highlighted: boolean } | null
    process.stdout.write(`smoke: a notification click placed the notified message at ${JSON.stringify(placed)}\n`)
    if (!placed?.highlighted) throw new Error('a notification click did not highlight the notified message')
    const start = placed.height > placed.view ? placed.top >= -2 && placed.top <= 2 : placed.top >= 0 && placed.top + placed.height <= placed.view
    if (!start) throw new Error(`a notification click did not show the notified message from its start: ${JSON.stringify(placed)}`)
  }
}
