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
  state, panel arrangement and saved section. The current desktop captures
  the primary window's outer bounds in physical pixels on explicit save.
  `ResearchV1` names the fixed six-chart Markets grid with context and replay
  panels and the Designer canvas with library, inspector, preview and timeline.
  Physical placement and additional native windows are pending.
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

## Recovery

Title-bar Close, Alt+F4 and Windows close requests wait for queued edits,
including navigation and chart selections made while a save is finishing.
If saving fails, the window stays open with a warning. Retry the edit or
close again to discard the unsaved change. Closing leaves the backend running.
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

The debug smoke test requires an isolated `WEBVIEW2_USER_DATA_FOLDER` for
profile storage. It never falls back to the normal desktop profile. Tests
cover two-window state without assuming physical monitor topology and use a
disposable runtime to check reset, explicit stop and profile removal.
