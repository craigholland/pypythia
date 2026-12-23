//! One native writer per desktop profile. The WebView cannot supply a path.
use super::{event_id, Edit, Profile, Session, Snapshot, View, Window};
use serde_json::Value;
use std::{
    collections::BTreeSet,
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};
use uuid::Uuid;

const CURRENT: &str = "profile.json";
const BACKUP: &str = "previous.json";
const DAMAGED: &str = "Desktop profile damaged. Originals kept. Using temporary defaults.";
const NEWER: &str = "This desktop profile needs a newer version. Changes will not be saved.";
const UNAVAILABLE: &str = "Desktop profile unavailable. Changes will not be saved.";
const FAILED: &str = "Could not save the desktop profile. Check its folder and try again.";

// Resolve existing junctions before comparing even a not-yet-created profile.
fn resolved(path: &Path) -> Option<PathBuf> {
    if !path.is_absolute() {
        return None;
    }
    if path.try_exists().ok()? {
        return Some(PathBuf::from(
            path.canonicalize().ok()?.to_str()?.to_lowercase(),
        ));
    }
    Some(resolved(path.parent()?)?.join(path.file_name()?.to_str()?.to_lowercase()))
}

pub fn separate_directory(
    path: PathBuf,
    runtime: impl Iterator<Item = PathBuf>,
) -> Option<PathBuf> {
    let profile = resolved(&path)?;
    for root in runtime.filter(|p| !p.as_os_str().is_empty()) {
        let other = resolved(&root)?;
        if profile.starts_with(&other) || other.starts_with(&profile) {
            return None;
        }
    }
    Some(path)
}

#[derive(Default)]
struct Loaded {
    profile: Profile,
    good: Option<Vec<u8>>,
    warning: Option<&'static str>,
}

pub struct Store {
    writer: Option<(PathBuf, File)>,
    state: Mutex<Loaded>,
}

fn read(path: &Path) -> Result<Option<Vec<u8>>, &'static str> {
    match fs::read(path) {
        Ok(data) => Ok(Some(data)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(UNAVAILABLE),
    }
}

fn decode(bytes: &[u8]) -> Result<Profile, &'static str> {
    let mut data: Value = serde_json::from_slice(bytes).map_err(|_| DAMAGED)?;
    for version in [&data["version"], &data["layout"]["version"]] {
        match version.as_u64() {
            Some(1) => {}
            Some(n) if n > 1 => return Err(NEWER),
            _ => return Err(DAMAGED),
        }
    }
    // A bad override must never discard another window or the saved document.
    let session = data["session"].take();
    data["session"] = serde_json::to_value(Session::default()).unwrap();
    let mut profile: Profile = serde_json::from_value(data).map_err(|_| DAMAGED)?;
    let mut seen = BTreeSet::new();
    if profile.layout.id.is_empty()
        || !profile.read_ids.iter().all(|s| event_id(s))
        || profile.layout.windows.iter().any(|w| {
            w.id.is_empty()
                || !w
                    .id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
                || !seen.insert(w.id.as_str())
                || (!w.primary && !w.id.starts_with("research-"))
                || w.primary != (w.id == "main")
                || !w.placement.valid()
        })
        || !seen.contains("main")
    {
        return Err(DAMAGED);
    }
    if session["layout_id"] == profile.layout.id {
        profile.session.layout_id.clone_from(&profile.layout.id);
        for window in &profile.layout.windows {
            if let Ok(view) = serde_json::from_value::<View>(session["windows"][&window.id].clone())
            {
                profile.session.windows.insert(window.id.clone(), view);
            }
        }
    }
    Ok(profile)
}

fn load(dir: &Path) -> Result<Loaded, &'static str> {
    let current = read(&dir.join(CURRENT))?;
    if let Some(bytes) = current.as_ref() {
        match decode(bytes) {
            Ok(profile) => {
                return Ok(Loaded {
                    profile,
                    good: current,
                    warning: None,
                })
            }
            Err(DAMAGED) => {}
            Err(error) => return Err(error),
        }
    }
    if let Some(bytes) = read(&dir.join(BACKUP))? {
        return Ok(Loaded {
            profile: decode(&bytes)?,
            good: None, // Never rotate the damaged primary over the recovered copy.
            warning: Some(
                "Recovered the last good desktop profile. Check the layout before saving.",
            ),
        });
    }
    if current.is_some() {
        Err(DAMAGED)
    } else {
        Ok(Loaded::default())
    }
}

pub(crate) fn replace(dir: &Path, name: &str, bytes: &[u8]) -> io::Result<()> {
    let temp = dir.join(format!("{}.tmp", Uuid::new_v4()));
    let mut file = File::create_new(&temp)?;
    let written = file.write_all(bytes).and_then(|_| file.sync_all());
    drop(file);
    let result = written.and_then(|_| fs::rename(&temp, dir.join(name)));
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

impl Store {
    // The notification mirror shares the profile's lifetime lock, not its document.
    pub fn writer_directory(&self) -> Option<&Path> {
        self.writer.as_ref().map(|(dir, _)| dir.as_path())
    }

    pub fn open(dir: Option<PathBuf>) -> Self {
        let Some(dir) = dir else {
            return Self::temporary(UNAVAILABLE);
        };
        let lock = fs::create_dir_all(&dir).and_then(|_| {
            File::options()
                .create(true)
                .truncate(false)
                .read(true)
                .write(true)
                .open(dir.join("profile.lock"))
        });
        let Ok(lock) = lock else {
            return Self::temporary(UNAVAILABLE);
        };
        let exclusive = lock.try_lock().is_ok();
        let mut state = match load(&dir) {
            Ok(state) => state,
            Err(warning) => return Self::temporary(warning),
        };
        if !exclusive {
            state.warning = Some("Desktop profile in use. Changes will not be saved here.");
        }
        Self {
            writer: exclusive.then_some((dir, lock)),
            state: Mutex::new(state),
        }
    }

    fn temporary(warning: &'static str) -> Self {
        Self {
            writer: None,
            state: Mutex::new(Loaded {
                warning: Some(warning),
                ..Loaded::default()
            }),
        }
    }

    pub fn records(&self) -> Result<Vec<(Window, View)>, &'static str> {
        let state = self.state.lock().map_err(|_| UNAVAILABLE)?;
        state
            .profile
            .layout
            .windows
            .iter()
            .map(|w| Ok((w.clone(), state.profile.snapshot(&w.id, None)?.view)))
            .collect()
    }

    pub fn apply(
        &self,
        label: &str,
        edit: Edit,
        capture: Option<Vec<(Window, View)>>,
    ) -> Result<Snapshot, &'static str> {
        let mut state = self.state.lock().map_err(|_| UNAVAILABLE)?;
        if matches!(edit, Edit::Load {}) {
            return state.profile.snapshot(label, state.warning);
        }
        let (dir, _) = self
            .writer
            .as_ref()
            .ok_or(state.warning.unwrap_or(UNAVAILABLE))?;
        let mut next = state.profile.clone();
        next.edit(label, edit, capture, || Uuid::new_v4().to_string())?;
        let bytes = serde_json::to_vec_pretty(&next).map_err(|_| FAILED)?;
        if let Some(prior) = &state.good {
            replace(dir, BACKUP, prior).map_err(|_| FAILED)?;
        }
        replace(dir, CURRENT, &bytes).map_err(|_| FAILED)?;
        *state = Loaded {
            profile: next,
            good: Some(bytes),
            warning: None,
        };
        state.profile.snapshot(label, None)
    }
}
