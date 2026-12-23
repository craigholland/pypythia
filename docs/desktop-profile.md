# Desktop profile and recovery

The native desktop owns one versioned JSON document under the per-user local
application data directory, `local.pypythia.desktop\Profile\profile.json`.
Close the desktop before moving this folder. Keep it separate from the
runtime. Runtime reset leaves it alone. Removing the **entire Profile folder**
starts a clean desktop without changing runtime state, saved requests or
receipts. Deleting just the current JSON may recover the previous copy.

## What resumes

- The saved layout has a schema version and identity. Each window has a stable
  label, primary flag, Research mode, monitor assignment, bounds, maximized
  state, panel arrangement and saved section. Explicit save captures each
  window's normal outer bounds in physical pixels, work area origin and scale.
  `ResearchV1` names the fixed six-chart Markets grid with context and replay
  panels and the Designer canvas with library, inspector, preview and timeline.
- The session holds a last section and selected chart interval per window.
  Click a Markets interval to select it and again to clear it. A session must
  match the layout identity. Unknown windows and invalid overrides are ignored.
  Navigation and F11 never replace the saved layout or prompt on close. Focus
  mode lasts only for that window's current session.
- **Save Layout** captures current sections with a fresh layout identity.
  **Restore Saved Layout** clears the session. Confirming **Restore Defaults**
  saves one primary Research Overview window and clears session overrides.
  For example, save Expression Designer, navigate to Results, close and reopen.
  Results resumes. Restore the saved layout and reopen to return to Designer.
- Settings use dark appearance, UTC, 24-hour time, YYYY-MM-DD and Monday week
  starts by default. An optional local clock accompanies UTC. The week preview
  follows the selected starting day. Display choices never rewrite timestamps.
  Apply and OK save the pending preferences. Cancel leaves applied changes
  intact. Only explicit controls in Runtime Diagnostics operate the backend.
- Read history is a set of exact event IDs. Marking the same ID twice is
  harmless. No cursor, journal entries or delivery actions belong to this
  document. Notification delivery is pending.

## Arrange displays

The primary window starts on the Windows primary display. Open **Displays**
there or use **Settings → Displays**. The map shows connected monitors in
Windows coordinates. Each entry gives the resolution, scale, origin and usable
area. Enabled means at least one Research window uses the display. Add a
window there or choose a destination beside an existing window. Moving the
primary keeps its global controls with it. These actions leave Windows
settings unchanged.

Placement accounts for the taskbar, negative coordinates and changes in
display scale. Where possible the desktop uses displays with at least
760 × 560 logical pixels available. Smaller displays stay listed and inactive.
If none fits, the primary uses the available Windows primary work area.

An asterisk marks a change to the current arrangement. Dragging, resizing,
maximizing, adding or closing a window can cause it. Each new window keeps its
session in memory until saved. Closing the primary with structural changes
offers **Save**, **Discard** and **Cancel**. Save records the arrangement
and current sections before exit. Discard leaves the saved structure and
valid per-window session changes in place. Cancel or a failed save keeps
the desktop open. Restore Saved Layout recreates closed saved windows and
removes unsaved additions. All windows share one desktop health monitor.

## Unavailable monitors

The native profile keeps the monitor interface identity when Windows supplies
it. Older placements and monitors without that identity use the Windows
display name. If a saved monitor is unavailable, the primary opens on a
reachable display. Use **Review placement** to choose a temporary destination
for a missing secondary. Even Save Layout keeps the original mapping for
temporarily relocated windows. Reconnect and use **Refresh displays** to
return them to their assignments, or reopen the desktop. Restore Saved Layout
also returns to the saved sections.

## Recovery

Title-bar Close, Alt+F4 and Windows close requests wait for queued edits,
including navigation and chart selections made while a save is finishing.
If a navigation write fails, retry the edit or close that window again to
discard the unsaved change. If another window cannot finish, check it before
retrying. Closing leaves the backend running.
Force-quitting the process can interrupt a pending save.

A single native writer serializes edits. Another desktop instance can view
the profile and shows a warning if it cannot save. Close the other instance
and reopen to obtain write access. If a save fails, keep the edited dialog
open, check disk space and folder access, then retry. The last successful
state stays authoritative. Unsaved changes cannot survive a process exit.

The writer flushes a temporary file in the same folder before replacing a
document. It keeps the previous valid document in `previous.json`. A partial
temporary file is ignored. If the current document is missing or damaged,
the desktop tries the previous valid copy and shows a warning. An unsupported
newer version stays untouched. If neither copy is usable, the desktop uses
temporary defaults. Close the desktop and preserve the folder before restoring
a known good copy or opening it with a compatible version.

## Local checks

Run `pwsh -NoProfile -File .\tools\check.ps1 -Offline -Live` with the
prerequisites in the README. The debug smoke fixture uses a disposable home,
runtime and `WEBVIEW2_USER_DATA_FOLDER` for profile storage. The regular smoke
window exits after its first observation. In `tests/test_live_windows.py`,
`PYPYTHIA_SMOKE=windows` enables fixed commands on stdin for hidden native
windows. It requires the isolated WebView folder under that test home.

The fixture checks connected display geometry and subscriptions. It simulates
missing assignments by changing the disposable document. Separately verify
readability, dragging and independent F11 on physical displays. Check unplug,
temporary placement and reconnect on an approved test system.
