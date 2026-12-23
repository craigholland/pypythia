//! Desktop-owned state. Only explicit layout actions can change the saved structure.
mod disk;
pub mod layout;
#[cfg(test)]
mod tests;

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) use disk::replace;
pub use disk::{separate_directory, Store};

#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Serialize)]
pub enum Section {
    #[default]
    Overview,
    Markets,
    Fundamentals,
    Indicators,
    #[serde(rename = "Expression Designer")]
    Designer,
    Experiments,
    Results,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct View {
    pub section: Section,
    // A selected chart is view state, never a research object or a structural edit.
    timeframe: Option<Timeframe>,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
enum Timeframe {
    #[serde(rename = "1W")]
    Weekly,
    #[serde(rename = "1D")]
    Daily,
    #[serde(rename = "4H")]
    FourHours,
    #[serde(rename = "1H")]
    Hourly,
    #[serde(rename = "15m")]
    FifteenMinutes,
    #[serde(rename = "5m")]
    FiveMinutes,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Preferences {
    twelve_hour: bool,
    month_first: bool,
    sunday_first: bool,
    local_clock: bool,
}

#[derive(Clone, Deserialize, Serialize)]
enum Mode {
    Research,
}

// Research v1 has a fixed panel structure, including the six-chart grid and designer.
#[derive(Clone, Deserialize, Serialize)]
enum Panels {
    ResearchV1,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct Placement {
    pub monitor: String,
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub maximized: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference: Option<layout::Reference>,
}

impl Placement {
    fn valid(&self) -> bool {
        !self.monitor.trim().is_empty()
            && self.width > 0
            && self.height > 0
            && self
                .reference
                .as_ref()
                .is_none_or(|r| r.scale.is_finite() && r.scale > 0.)
    }
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Window {
    pub id: String,
    pub primary: bool,
    mode: Mode,
    pub placement: Placement,
    panels: Panels,
    pub section: Section,
}

#[derive(Clone, Deserialize, Serialize)]
struct Layout {
    version: u32,
    id: String,
    windows: Vec<Window>,
}

impl Default for Layout {
    fn default() -> Self {
        Self {
            version: 1,
            id: "initial".into(),
            windows: vec![Window {
                id: "main".into(),
                primary: true,
                mode: Mode::Research,
                placement: Placement {
                    monitor: "primary".into(),
                    x: 0,
                    y: 0,
                    width: 1280,
                    height: 800,
                    maximized: false,
                    reference: None,
                },
                panels: Panels::ResearchV1,
                section: Section::Overview,
            }],
        }
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
struct Session {
    layout_id: String,
    windows: BTreeMap<String, View>,
}

#[derive(Clone, Deserialize, Serialize)]
struct Profile {
    version: u32,
    layout: Layout,
    session: Session,
    preferences: Preferences,
    read_ids: BTreeSet<String>,
}

impl Default for Profile {
    fn default() -> Self {
        Self {
            version: 1,
            layout: Layout::default(),
            session: Session::default(),
            preferences: Preferences::default(),
            read_ids: BTreeSet::new(),
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
pub enum Edit {
    Load {},
    Navigate { view: View },
    Save { view: View },
    Restore {},
    Defaults { confirmed: bool },
    Preferences { preferences: Preferences },
    Read { ids: Vec<String> },
}

#[derive(Serialize)]
pub struct Snapshot {
    pub view: View,
    pub saved: Section,
    preferences: Preferences,
    read_ids: BTreeSet<String>,
    warning: Option<&'static str>,
}

fn event_id(s: &str) -> bool {
    s.len() == 32
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

impl Profile {
    fn window(&self, label: &str) -> Result<&Window, &'static str> {
        self.layout
            .windows
            .iter()
            .find(|w| w.id == label)
            .ok_or("Unknown desktop window.")
    }

    fn snapshot(
        &self,
        label: &str,
        warning: Option<&'static str>,
    ) -> Result<Snapshot, &'static str> {
        let saved = self.window(label)?.section;
        let mut view = View {
            section: saved,
            ..View::default()
        };
        if self.session.layout_id == self.layout.id {
            if let Some(last) = self.session.windows.get(label) {
                view = *last;
            }
        }
        Ok(Snapshot {
            view,
            saved,
            preferences: self.preferences,
            read_ids: self.read_ids.clone(),
            warning,
        })
    }

    fn edit(
        &mut self,
        label: &str,
        edit: Edit,
        capture: Option<Vec<(Window, View)>>,
        new_id: impl FnOnce() -> String,
    ) -> Result<(), &'static str> {
        if !self.window(label)?.primary && !matches!(edit, Edit::Navigate { .. } | Edit::Load {}) {
            return Err("Only the primary window can change desktop settings.");
        }
        match edit {
            Edit::Load {} => {}
            Edit::Navigate { view } => {
                self.session.layout_id.clone_from(&self.layout.id);
                self.session.windows.insert(label.into(), view);
            }
            Edit::Save { view } => {
                let captured = capture.ok_or("Could not read the current layout.")?;
                let mut views = BTreeMap::new();
                let mut windows = Vec::new();
                for (mut window, current) in captured {
                    let current = if window.primary { view } else { current };
                    if !window.placement.valid()
                        || window.primary != (window.id == "main")
                        || views.insert(window.id.clone(), current).is_some()
                    {
                        return Err("Invalid desktop layout.");
                    }
                    window.section = current.section;
                    windows.push(window);
                }
                if !views.contains_key("main") {
                    return Err("Missing primary window.");
                }
                self.layout.windows = windows;
                self.session.windows = views;
                self.layout.id = new_id();
                self.session.layout_id.clone_from(&self.layout.id);
            }
            Edit::Restore {} => self.session = Session::default(),
            Edit::Defaults { confirmed } => {
                if !confirmed {
                    return Err("Confirm Restore Defaults first.");
                }
                self.layout = Layout {
                    id: new_id(),
                    ..Layout::default()
                };
                self.session = Session::default();
            }
            Edit::Preferences { preferences } => self.preferences = preferences,
            Edit::Read { ids } => {
                if !ids.iter().all(|s| event_id(s)) {
                    return Err("Invalid notification ID.");
                }
                self.read_ids.extend(ids);
            }
        }
        Ok(())
    }
}
