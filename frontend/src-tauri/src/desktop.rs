//! One native arrangement per desktop. Window labels come from Tauri, never from a
//! profile edit. Only the primary can change the saved structure or create windows.
mod drain;
mod placement;
use crate::profile::{
    layout::{assigned, fallback, Display, Slot},
    Edit, Placement, Section, Snapshot, Store, View,
};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    sync::{Arc, Mutex},
};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow};
use uuid::Uuid;
type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action {
    Inspect,
    Add { display: String },
    Move { window: String, display: String },
    Show { window: String },
}

#[derive(Serialize)]
pub struct Projection {
    pub displays: Vec<Display>,
    windows: Vec<Row>,
    dirty: bool,
}
#[cfg(debug_assertions)]
impl Projection {
    pub fn absent(&self) -> Option<String> {
        self.windows
            .iter()
            .find(|w| w.display.is_none())
            .map(|w| w.id.clone())
    }
}
#[derive(Serialize)]
struct Row {
    id: String,
    section: Section,
    assignment: String,
    display: Option<String>,
    missing: bool,
}

#[derive(Default)]
struct Scene {
    screens: Vec<Display>,
    slots: BTreeMap<String, Slot>,
    removed: bool,
}

impl Scene {
    fn dirty(&self) -> bool {
        self.removed || self.slots.values().any(Slot::dirty)
    }

    fn project(&self) -> Projection {
        Projection {
            displays: self.screens.clone(),
            dirty: self.dirty(),
            windows: self
                .slots
                .values()
                .map(|s| Row {
                    id: s.saved.id.clone(),
                    section: s.view.section,
                    assignment: s.target.monitor.clone(),
                    display: s.actual.as_ref().map(|p| p.monitor.clone()),
                    missing: s.temporary,
                })
                .collect(),
        }
    }

    fn restore(&mut self, app: &AppHandle, store: &Store) -> Result<()> {
        let slots = store
            .records()?
            .into_iter()
            .map(|(w, v)| (w.id.clone(), Slot::restore(w, v)))
            .collect();
        self.slots = slots;
        self.removed = false;
        self.screens = placement::screens(app)?;
        for w in app.webview_windows().into_values() {
            if !self.slots.contains_key(w.label()) {
                w.destroy()?;
            }
        }
        self.reposition(app)
    }

    fn reposition(&mut self, app: &AppHandle) -> Result<()> {
        self.arrange(
            |label| app.get_webview_window(label).is_some(),
            |label, p, screens| placement::place(app, label, p, screens),
        )
    }

    fn arrange(
        &mut self,
        exists: impl Fn(&str) -> bool,
        mut place: impl FnMut(&str, &Placement, &[Display]) -> Result<Placement>,
    ) -> Result<()> {
        let screens = &self.screens;
        let backup = fallback(screens);
        let primary_missing = assigned(screens, &self.slots["main"].target).is_none();
        let share = primary_missing
            && self
                .slots
                .values()
                .any(|s| assigned(screens, &s.target) == Some(backup));
        // The main label sorts before research-* labels. Place it last so its
        // Displays controls remain reachable even where two frames cannot fit.
        for (label, slot) in self.slots.iter_mut().rev() {
            let screen = assigned(screens, &slot.target);
            slot.temporary = screen.is_none();
            // Reserve a missing secondary without inventing a new assignment.
            if slot.temporary && !slot.saved.primary && !exists(label) {
                slot.actual = None;
                continue;
            }
            let destination = screen.unwrap_or(backup);
            let tile = if share && destination == backup {
                destination.half(slot.saved.primary)
            } else {
                None
            };
            slot.tiled = tile.is_some();
            let p = tile.unwrap_or_else(|| {
                destination.fit(
                    &slot.target,
                    slot.temporary || slot.target.monitor == "primary",
                )
            });
            let observed = place(label, &p, screens)?;
            slot.placed(p, observed);
        }
        Ok(())
    }

    fn refresh(&mut self, app: &AppHandle) -> Result<()> {
        let screens = placement::screens(app)?;
        let mut closed = Vec::new();
        for (label, s) in &self.slots {
            if s.actual.is_some() && !s.saved.primary && app.get_webview_window(label).is_none() {
                closed.push(label.clone());
            }
        }
        for label in closed {
            self.removed |= !self.slots.remove(&label).unwrap().added;
        }
        if screens != self.screens {
            self.screens = screens;
            return self.reposition(app);
        }
        for (label, s) in &mut self.slots {
            if let (Some(w), Some(previous)) = (app.get_webview_window(label), s.actual.as_ref()) {
                let actual = placement::read(&w, &self.screens, previous)?;
                let display = assigned(&self.screens, &actual);
                if display.is_none() {
                    // A drag onto a display too small for the shell cannot strand the controls.
                    let p = fallback(&self.screens).fit(previous, true);
                    let observed = placement::place(app, label, &p, &self.screens)?;
                    s.placed(p, observed);
                } else {
                    s.observe(actual);
                }
            }
        }
        Ok(())
    }

    fn change(&mut self, app: &AppHandle, action: Action) -> Result<Projection> {
        self.refresh(app)?;
        let (display, window) = match action {
            Action::Inspect => return Ok(self.project()),
            Action::Show { window } => {
                let slot = self.slots.get(&window).ok_or("Window closed.")?;
                if slot.saved.primary || slot.actual.is_none() {
                    return Err("Choose an active secondary window.".into());
                }
                let w = app.get_webview_window(&window).ok_or("Window closed.")?;
                if !crate::smoke() {
                    if w.is_minimized()? {
                        w.unminimize()?;
                    }
                    w.set_focus()?;
                }
                return Ok(self.project());
            }
            Action::Add { display } => (display, None),
            Action::Move { display, window } => (display, Some(window)),
        };
        let screen = self
            .screens
            .iter()
            .find(|s| s.name == display && s.usable)
            .ok_or("Choose an available display.")?;
        if let Some(id) = window {
            let slot = self.slots.get_mut(&id).ok_or("Window closed.")?;
            let p = screen.fit(slot.actual.as_ref().unwrap_or(&slot.target), true);
            let actual = placement::place(app, &id, &p, &self.screens)?;
            slot.tiled = false;
            if slot.temporary {
                slot.placed(p, actual);
            } else {
                slot.target = slot.placed(p, actual).clone();
            }
        } else {
            let id = format!("research-{}", Uuid::new_v4());
            let mut slot = Slot::add(id.clone(), screen);
            slot.actual = Some(placement::place(app, &id, &slot.target, &self.screens)?);
            self.slots.insert(id, slot);
        }
        Ok(self.project())
    }

    fn save(&mut self, store: &Store, view: View) -> Result<Snapshot> {
        let capture = self.slots.values().map(Slot::capture).collect();
        let snapshot = store.apply("main", Edit::Save { view }, Some(capture))?;
        #[cfg(debug_assertions)]
        if crate::smoke::enabled() {
            println!("SAVED");
        }
        for (w, v) in store.records()? {
            let slot = self.slots.get_mut(&w.id).unwrap();
            slot.saved = w;
            slot.target = slot.saved.placement.clone();
            slot.added = false;
            slot.view = v;
        }
        self.removed = false;
        Ok(snapshot)
    }

    fn edit(
        &mut self,
        app: &AppHandle,
        store: &Store,
        label: &str,
        edit: Edit,
    ) -> Result<Snapshot> {
        let slot = self
            .slots
            .get_mut(label)
            .ok_or("Window no longer in layout.")?;
        if slot.added {
            // Unsaved windows have an in-memory session only. Discard cannot
            // introduce an override pointing to a nonexistent saved window.
            match edit {
                Edit::Navigate { view } => slot.view = view,
                Edit::Load {} => {}
                _ => return Err("Only the primary can change settings.".into()),
            }
            let mut snapshot = store.apply("main", Edit::Load {}, None)?;
            snapshot.view = slot.view;
            snapshot.saved = slot.saved.section;
            return Ok(snapshot);
        }
        if let Edit::Save { view } = edit {
            if label != "main" {
                return Err("Only the primary can save.".into());
            }
            self.refresh(app)?;
            return self.save(store, view);
        }
        let restore = matches!(edit, Edit::Defaults { .. } | Edit::Restore {});
        let snapshot = store.apply(label, edit, None)?;
        slot.view = snapshot.view;
        if restore {
            self.restore(app, store)?;
        }
        Ok(snapshot)
    }
}

pub struct Desktop {
    scene: Mutex<Scene>,
    // Keep window membership stable during a drain. Never take this lock for
    // navigation, subscription or acknowledgements from another WebView.
    structure: Mutex<()>,
    store: Arc<Store>,
    drain: drain::Drain,
}

#[cfg(test)]
mod tests;

impl Desktop {
    pub fn start(app: &AppHandle, store: Arc<Store>) -> Result<()> {
        app.manage(Self {
            scene: Mutex::default(),
            structure: Mutex::new(()),
            store,
            drain: drain::Drain::default(),
        });
        let desktop = app.state::<Self>();
        desktop.scene.lock().unwrap().restore(app, &desktop.store)?;
        Ok(())
    }

    pub fn inspect(&self, app: &AppHandle, action: Action) -> Result<Projection> {
        let _operation = self.structure.lock().unwrap();
        self.scene.lock().unwrap().change(app, action)
    }

    fn profile(&self, app: &AppHandle, label: &str, edit: Edit) -> Result<Snapshot> {
        let layout = matches!(
            edit,
            Edit::Save { .. } | Edit::Restore {} | Edit::Defaults { .. }
        );
        let notify = layout || matches!(edit, Edit::Preferences { .. });
        let updated = !matches!(edit, Edit::Load {});
        let apply = || {
            self.scene
                .lock()
                .unwrap()
                .edit(app, &self.store, label, edit)
        };
        let snapshot = if layout {
            if label != "main" {
                return Err("Only the primary can change the layout.".into());
            }
            let _operation = self.structure.lock().unwrap();
            self.drain.run(app, apply)?
        } else {
            apply()?
        };
        if notify {
            for w in app
                .webview_windows()
                .into_values()
                .filter(|w| w.label() != "main")
            {
                let _ = w.emit_to(w.label(), "profile-updated", layout);
            }
        }
        if updated {
            changed(app);
        }
        Ok(snapshot)
    }

    fn close(&self, app: &AppHandle, decision: Decision) -> Result<bool> {
        let _operation = self.structure.lock().unwrap();
        let mut scene = self.scene.lock().unwrap();
        scene.refresh(app)?;
        if scene.dirty() && matches!(decision, Decision::Check) {
            #[cfg(debug_assertions)]
            if crate::smoke::enabled() {
                println!("PROMPT");
            }
            return Ok(false);
        }
        drop(scene);
        self.drain.run(app, || {
            let mut scene = self.scene.lock().unwrap();
            scene.refresh(app)?;
            match decision {
                Decision::Check if scene.dirty() => return Ok(false),
                Decision::Save => {
                    let view = scene.slots["main"].view;
                    scene.save(&self.store, view)?;
                }
                _ => {} // Discard drops the live structure. Valid saved-window sessions remain.
            }
            for w in app
                .webview_windows()
                .into_values()
                .filter(|w| w.label() != "main")
            {
                w.destroy()?;
            }
            Ok(true)
        })
    }
}
pub fn changed(app: &AppHandle) {
    let _ = app.emit_to("main", "desktop-changed", ());
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Check,
    Save,
    Discard,
}

// Window creation on Windows must not run inside a synchronous IPC handler.
async fn run<T: Send + 'static>(
    window: WebviewWindow,
    work: impl FnOnce(&Desktop, &AppHandle, &str) -> Result<T> + Send + 'static,
) -> std::result::Result<T, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let app = window.app_handle();
        work(&app.state::<Desktop>(), app, window.label()).map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn desktop_profile(
    window: WebviewWindow,
    change: Edit,
) -> std::result::Result<Snapshot, String> {
    run(window, move |d, app, label| {
        #[cfg(debug_assertions)]
        if crate::smoke::enabled() && label != "main" && matches!(change, Edit::Navigate { .. }) {
            crate::smoke::before_navigation();
        }
        d.profile(app, label, change)
    })
    .await
}
#[tauri::command]
pub async fn desktop_layout(
    window: WebviewWindow,
    operation: Action,
) -> std::result::Result<Projection, String> {
    run(window, move |d, app, label| {
        if label != "main" {
            return Err("Only the primary can arrange windows.".into());
        }
        d.inspect(app, operation)
    })
    .await
}
#[tauri::command]
pub async fn desktop_close(
    window: WebviewWindow,
    decision: Decision,
) -> std::result::Result<bool, String> {
    run(window, move |d, app, label| {
        if label != "main" {
            return Err("Only the primary can close the desktop.".into());
        }
        let result = d.close(app, decision);
        #[cfg(debug_assertions)]
        if crate::smoke::enabled() && result.is_err() {
            println!("CLOSE_FAILED");
        }
        result
    })
    .await
}
#[tauri::command]
pub fn desktop_ready(window: WebviewWindow, token: String, saved: bool) {
    window
        .state::<Desktop>()
        .drain
        .acknowledge(window.label(), token, saved);
}
