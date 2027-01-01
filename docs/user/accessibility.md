# Keyboard and accessibility

## Navigate without a pointer

Use **Tab** and **Shift+Tab** between controls. The visible outline marks keyboard
focus. **Enter** or **Space** activates buttons; arrows change native select or
radio controls. In menus, **Up/Down** moves and **Home/End** selects an endpoint.
**Escape** dismisses a menu and returns to its opener.

Confirmation dialogs keep Tab inside. Escape cancels, rather than activating a
destructive action. View shortcuts do not act behind an open confirmation.

| Shortcut | Action |
|---|---|
| Enter in Message | Send or run the selected slash command; not during IME composition. |
| Shift+Enter | Insert a newline. |
| Ctrl+. (⌘. on macOS) in Message | Ask the current request to stop; completed effects remain. |
| Ctrl+K or Ctrl+Shift+F (⌘K or ⇧⌘F on macOS) | Show/hide conversation search. |
| Ctrl+, (⌘, on macOS) | Open Settings, or return to chat. |
| Ctrl+W (⌘W on macOS) | Close/hide the window, not stop Odin. |
| Ctrl+Q (⌘Q on macOS) | Exit Odin, including without a tray. |

On macOS the other shortcuts in this table use Control (⌃) as listed, not ⌘.

With slash suggestions open, Up/Down selects, Home/End moves to an endpoint, Tab
completes once, and Escape dismisses suggestions without discarding the draft.
The next Tab can leave Message.

## Common tasks

1. Tab to **Settings** and press Enter. Navigate among the ten curated sections;
   **Back to chat** returns to chat. **Advanced settings** is a secondary button
   in **General → Support and advanced**, not a primary navigation entry.
   In **Models and providers**, Tab through **Model** and supported **Reasoning
   effort**, then use the group's **Save** or **Cancel** for unsaved changes.
   Changing a model selection, pressing Enter in it or leaving it is not a save.
2. Tab to **New chat**, activate it and move to **Message**. Type a request and send
   with Enter, or use Shift+Enter for more lines. Message starts at one line,
   grows to eight visible lines (less in a short/high-zoom view), then scrolls
   internally. Its short hint and errors are linked to the field; growing does
   not discard the draft. Icon-only Attach and Send controls retain named actions.
3. Tab to **Attach files**. Choose a file in the desktop dialog, or Escape to
   cancel. Check its named upload state and Remove control.
4. On a reply, activate **Copy**, choose Markdown or plain text, and return to its
   opener. On a file card, **Save as…** opens the native destination dialog.
5. Use Ctrl+Shift+F (⇧⌘F on macOS), enter search terms and open a hit. **Back to latest** returns
   to current messages. Tab to **Conversation history** to scroll by keyboard.
6. Open the conversation's named **Actions** menu. Use arrows and Escape. In
   Rename or another dialog, Tab in either direction stays inside until dismissed.
7. Use the **View** menu's zoom controls to enlarge content. Message, Settings,
   errors and result controls remain in scrollable regions when enlarged.
8. Reopen Odin from the launcher after Close, then use Ctrl+Q to Exit.

Use the Work column and report controls described in
[Background work](background-work.md). In a narrow window Work opens as a dialog:
Tab stays inside and Escape closes it. A service refusal is not an empty list
or proof a task completed.

Provider **Configure** buttons report whether their setup is expanded and work
while the provider is off. Save setup explicitly; enable the provider separately.
Provider keys use write-only **Store key**, **Replace key** and confirmed
**Remove key** actions. Cancelling a setup draft does not remove an already stored
key. Independent short fields may save on Enter/blur; long or explicit editors
require their Save. Follow the actual control, not a universal Enter-to-save rule.

**Set up later**, when offered in chat, saves dismissal of the setup invitation
across app restarts, not of operational or recovery warnings. It waits while a
sign-in is in progress: choose **Stop waiting** first. After it, **Show setup** by
the message box brings the invitation back. The banner announces its state only;
a temporary sign-in code is shown, never read out automatically. There is no persistent
success banner for an effective-ready provider, and absent setup status is not
announced as a fabricated readiness result. Use Settings and the connection state
when the invitation is absent.

## Screen readers and privacy

Controls, errors and file actions have contextual names. Task announcements
describe busy, queued, consumed, completed or unknown states. The transcript
does not read every tool output or unfinished draft aloud; navigate history to
read committed replies. Password fields are write-only. Temporary provider
sign-in codes are readable because you need them to finish login.

Notification previews are on by default. Turn them off in **General** if others
could see or hear them. Copied text goes to the system clipboard, which other
apps may inspect. Do not record credentials or private history in screenshots,
screen-reader recordings or support attachments.

## Limits and reporting a problem

Keyboard navigation, enlarged layout and named controls do not guarantee Orca
speech or that every desktop's native dialogs, keyring prompts, portals, tray and
notifications work. The **1.0.0 app supports Cinnamon/X11, GNOME/Wayland,
KDE/Wayland and Hyprland**, but that scope does not claim complete native
screen-reader coverage. **Computer use is supported on X11 only, at parity with
Odin**; Wayland computer use is planned for **1.1** and is refused with guidance
until then. Actual accessibility behavior can depend on desktop, screen reader
and display setup.

Earlier Raven-interface observations recorded Orca exercises in isolated
Cinnamon/X11 and GNOME/Wayland sessions: all seven task groups passed in each.
KDE/Wayland passed six of seven; the native Attach dialog was visible but its
controls were unavailable to the screen reader. Do not assume accessible
Attach/Save on KDE. This limitation remains recorded; the
[Linux release checklist](../release/linux-v1-checklist.md) defines the current
candidate gate rather than the earlier P3.6/D11 matrix. These observations do
not claim every desktop or version was tested, including Hyprland screen-reader
coverage. Those historical observations do not qualify the changed UI-v1 controls
or prove release readiness. The composer growth and best-effort window restoration
described here are source-verified behavior, not a new native accessibility matrix.
On native Wayland the app requests window size and maximized state, not position;
the compositor owns placement. See [Window size and placement](settings.md#window-size-and-placement).

Report **Desktop release** and **Engine build** separately from **General → About**,
package format, desktop/session (**X11** or **Wayland**),
screen reader/version, zoom/scaling, control name, expected result and actual
result. Reproduce with non-private content. Preserve unknown or quarantined
state rather than repeating input to demonstrate it. See [Recovery](recovery.md).
