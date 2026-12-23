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

    pub fn observe(&mut self, p: Placement) {
        if self.actual.as_ref() != Some(&p) && !self.temporary {
            self.target = p.clone();
        }
        self.actual = Some(p);
    }

    pub fn capture(&self) -> (Window, View) {
        let mut w = self.saved.clone();
        w.placement = if self.temporary {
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
