//! Monitor assignment and the in-memory arrangement, independent of native windows.
use super::{Mode, Panels, Placement, Section, View, Window};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Reference {
    pub x: i32,
    pub y: i32,
    pub scale: f64,
    pub device: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Rect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Display {
    pub name: String,
    #[serde(skip)]
    pub device: Option<String>,
    pub bounds: Rect,
    pub work: Rect,
    pub scale: f64,
    pub primary: bool,
    pub usable: bool,
}

impl Display {
    pub fn reference(&self) -> Reference {
        Reference {
            x: self.work.x,
            y: self.work.y,
            scale: self.scale,
            device: self.device.clone(),
        }
    }

    pub fn fits(&self) -> bool {
        self.work.width >= self.pixels(760) && self.work.height >= self.pixels(560)
    }

    fn pixels(&self, logical: u32) -> u32 {
        (logical as f64 * self.scale).round() as u32
    }

    // Share only a usable work area. A narrow screen can still switch windows.
    pub fn half(&self, first: bool) -> Option<Placement> {
        let width = self.work.width / 2;
        if width < self.pixels(760) || self.work.height < self.pixels(560) {
            return None;
        }
        let offset = if first { 0 } else { width };
        Some(Placement {
            monitor: self.name.clone(),
            x: self.work.x.saturating_add(offset as i32),
            y: self.work.y,
            width,
            height: self.work.height,
            maximized: false,
            reference: Some(self.reference()),
        })
    }

    // Windows uses signed physical coordinates. Rebase restored offsets on the
    // work area and preserve logical size across DPI and arrangement changes.
    pub fn fit(&self, p: &Placement, center: bool) -> Placement {
        let original = p.reference.as_ref();
        let ratio = if p.monitor == "primary" {
            self.scale
        } else {
            self.scale / original.map_or(self.scale, |r| r.scale)
        };
        let dimension = |value: u32, min, max| {
            ((value as f64 * ratio).round() as u32)
                .max(self.pixels(min))
                .min(max)
        };
        let width = dimension(p.width, 760, self.work.width);
        let height = dimension(p.height, 560, self.work.height);
        let axis = |pos: i32, old: Option<i32>, start: i32, room: u32| {
            let delta = if center {
                room as f64 / 2.
            } else {
                (pos as f64 - old.unwrap_or(start) as f64) * ratio
            };
            start.saturating_add(delta.round().clamp(0., room as f64) as i32)
        };
        Placement {
            monitor: self.name.clone(),
            x: axis(
                p.x,
                original.map(|r| r.x),
                self.work.x,
                self.work.width - width,
            ),
            y: axis(
                p.y,
                original.map(|r| r.y),
                self.work.y,
                self.work.height - height,
            ),
            width,
            height,
            maximized: p.maximized,
            reference: Some(self.reference()),
        }
    }
}

pub fn fallback(screens: &[Display]) -> &Display {
    screens
        .iter()
        .filter(|s| s.usable)
        .max_by_key(|s| s.primary)
        .expect("a usable display")
}

pub fn assigned<'a>(screens: &'a [Display], placement: &Placement) -> Option<&'a Display> {
    if placement.monitor == "primary" {
        return Some(fallback(screens));
    }
    let device = placement.reference.as_ref().and_then(|r| r.device.as_ref());
    screens.iter().find(|s| {
        s.usable
            && match device {
                Some(key) => s.device.as_ref() == Some(key),
                None => s.name == placement.monitor,
            }
    })
}

pub struct Slot {
    pub saved: Window,
    pub view: View,
    pub added: bool,
    // Target survives temporary placement, even across an explicit Save.
    pub target: Placement,
    pub actual: Option<Placement>,
    pub temporary: bool,
    pub tiled: bool,
    transition_from: Option<Placement>,
}

impl Slot {
    pub fn restore(saved: Window, view: View) -> Self {
        Self {
            target: saved.placement.clone(),
            saved,
            view,
            added: false,
            actual: None,
            temporary: false,
            tiled: false,
            transition_from: None,
        }
    }
    pub fn add(id: String, screen: &Display) -> Self {
        let p = Placement {
            monitor: "primary".into(),
            x: 0,
            y: 0,
            width: 1280,
            height: 800,
            maximized: false,
            reference: None,
        };
        let saved = Window {
            id,
            primary: false,
            mode: Mode::Research,
            panels: Panels::ResearchV1,
            placement: screen.fit(&p, true),
            section: Section::Overview,
        };
        Self {
            added: true,
            ..Self::restore(saved, View::default())
        }
    }
    pub fn dirty(&self) -> bool {
        self.added || self.target != self.saved.placement
    }

    pub fn placed(&mut self, requested: Placement, observed: Placement) -> &Placement {
        // Windows may still report the previous monitor or maximize state.
        // Don't rebase a maximized window's normal bounds on that old frame.
        let pending =
            requested.maximized != observed.maximized || requested.monitor != observed.monitor;
        self.transition_from = pending.then(|| observed.clone());
        self.actual.insert(if requested.maximized || pending {
            requested
        } else {
            observed
        })
    }

    pub fn observe(&mut self, p: Placement) {
        if let (Some(early), Some(expected)) = (&self.transition_from, &self.actual) {
            let mut normal = expected.clone();
            normal.maximized = false;
            if &p == early || (expected.maximized && p == normal) {
                return;
            }
            // A settled placement or a distinct user move ends reconciliation.
            self.transition_from = None;
        }
        if self.actual.as_ref() != Some(&p) && !self.temporary {
            self.tiled = false;
            self.target = p.clone();
        }
        self.actual = Some(p);
    }

    pub fn capture(&self) -> (Window, View) {
        let mut w = self.saved.clone();
        w.placement = if self.temporary || self.tiled {
            self.target.clone()
        } else {
            self.actual.clone().unwrap_or_else(|| self.target.clone())
        };
        w.section = self.view.section;
        (w, self.view)
    }
}

#[cfg(test)]
mod tests;
