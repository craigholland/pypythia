//! Atomic mirror of received journal pages. Only profile edits acknowledge reading.
use crate::profile::replace;
use pythia_client::events::{valid_content, Gap, RuntimeCursor, RuntimeEvent, RuntimeEventPage};
use serde::{Deserialize, Serialize};
use std::{
    collections::{HashMap, HashSet},
    fs, io,
    path::Path,
};

const FILE: &str = "notifications.json";
pub(super) const RETENTION: i64 = 90 * 86_400_000;

#[derive(Clone, Default, Serialize, Deserialize, PartialEq)]
enum Version {
    #[default]
    V1,
}

#[derive(Clone, Serialize, Deserialize, PartialEq)]
pub(super) struct Entry {
    // An offline confirmation has no journal position until the feed reconciles it.
    pub generation: Option<String>,
    #[serde(flatten)]
    pub event: RuntimeEvent,
}

#[derive(Clone, Serialize, Deserialize, PartialEq)]
pub(super) struct Missing {
    reported_at: String,
    generation: String,
    first: String,
    last: String,
}

#[derive(Clone, Default, Serialize, Deserialize, PartialEq)]
pub(super) struct Archive {
    version: Version,
    pub next: Option<RuntimeCursor>,
    pub events: Vec<Entry>,
    pub expired_at: Option<String>,
    pub replaced_at: Option<String>,
    pub missing: Vec<Missing>,
}

fn valid_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'))
}

fn timestamp(value: &str) -> Option<i64> {
    value
        .parse::<i64>()
        .ok()
        .filter(|n| *n > 0 && n.to_string() == value)
}

impl Archive {
    pub fn load(dir: &Path) -> io::Result<Self> {
        let data = match fs::read(dir.join(FILE)) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Self::default()),
            Err(e) => return Err(e),
        };
        let history: Self = serde_json::from_slice(&data)?;
        let mut ids = HashSet::new();
        let mut positions = HashMap::new();
        let invalid = || io::Error::from(io::ErrorKind::InvalidData);
        for row in &history.events {
            let event = &row.event;
            if !valid_content(event) || !ids.insert(&event.event_id) {
                return Err(invalid());
            }
            if let Some(generation) = &row.generation {
                let last = positions.entry(generation).or_insert(0);
                if !valid_id(generation) || event.sequence <= *last {
                    return Err(invalid());
                }
                *last = event.sequence;
            } else if event.sequence != 0
                || !matches!(event.kind, 3 | 4)
                || event.component != "supervisor"
            {
                return Err(invalid());
            }
        }
        if let Some(next) = &history.next {
            if !valid_id(&next.generation)
                || positions
                    .get(&next.generation)
                    .is_some_and(|last| *last > next.sequence)
            {
                return Err(invalid());
            }
        } else if !positions.is_empty() {
            return Err(invalid());
        }
        if history
            .expired_at
            .iter()
            .chain(&history.replaced_at)
            .any(|time| timestamp(time).is_none())
        {
            return Err(invalid());
        }
        for gap in &history.missing {
            if !valid_id(&gap.generation)
                || timestamp(&gap.reported_at).is_none()
                || !matches!((gap.first.parse::<u64>(),gap.last.parse::<u64>()), (Ok(a),Ok(b)) if a>0 && a<=b)
            {
                return Err(invalid());
            }
        }
        Ok(history)
    }

    pub fn save(&self, dir: &Path) -> io::Result<()> {
        replace(dir, FILE, &serde_json::to_vec(self)?)
    }

    pub fn expire(&mut self, now: i64) -> bool {
        let retained = |value: &String| timestamp(value).is_some_and(|t| t >= now - RETENTION);
        let mut changed = false;
        for marker in [&mut self.expired_at, &mut self.replaced_at] {
            if marker.as_ref().is_some_and(|t| !retained(t)) {
                *marker = None;
                changed = true;
            }
        }
        let count = self.events.len() + self.missing.len();
        self.missing.retain(|gap| retained(&gap.reported_at));
        self.events
            .retain(|e| e.event.occurred_at_unix_ms >= now - RETENTION);
        changed || self.events.len() + self.missing.len() != count
    }

    pub fn confirm(&mut self, event: RuntimeEvent, now: i64) -> bool {
        if event.occurred_at_unix_ms < now - RETENTION
            || self
                .events
                .iter()
                .any(|row| row.event.event_id == event.event_id)
        {
            return false;
        }
        self.events.push(Entry {
            generation: None,
            event,
        });
        true
    }

    // Build a candidate on a copy. A failed replacement cannot change the
    // delivery cursor, hide an offline confirmation, or consume part of a page.
    pub fn receive(&self, page: RuntimeEventPage, now: i64) -> Option<Self> {
        let next = page.next.expect("validated page cursor");
        let expired = page.gap == Gap::Expired as i32;
        if self.next.as_ref() == Some(&next)
            && page.events.is_empty()
            && (!expired || self.expired_at.is_some())
        {
            return None;
        }
        let mut candidate = self.clone();
        if expired {
            candidate.expired_at = Some(now.to_string());
        }
        if page.gap == Gap::Replaced as i32 {
            candidate.replaced_at = Some(now.to_string());
        }
        let mut last = self
            .next
            .as_ref()
            .filter(|c| c.generation == next.generation)
            .map(|c| c.sequence);
        let mut ids = HashSet::new();
        let mut pending = Vec::new();
        candidate.events.retain(|row| {
            if row.generation.is_some() {
                ids.insert(row.event.event_id.clone());
                true
            } else {
                pending.push(row.clone());
                false
            }
        });
        // A hole may be inside a page, or at its end on an empty rebase.
        for end in page
            .events
            .iter()
            .map(|e| e.sequence - 1)
            .chain([next.sequence])
        {
            if let Some(previous) = last.filter(|&previous| previous < end) {
                candidate.missing.push(Missing {
                    reported_at: now.to_string(),
                    generation: next.generation.clone(),
                    first: (previous + 1).to_string(),
                    last: end.to_string(),
                });
            }
            last = end.checked_add(1);
        }
        for event in page.events {
            if ids.insert(event.event_id.clone()) && event.occurred_at_unix_ms >= now - RETENTION {
                candidate.events.push(Entry {
                    generation: Some(next.generation.clone()),
                    event,
                });
            }
        }
        candidate.events.extend(
            pending
                .into_iter()
                .filter(|row| !ids.contains(&row.event.event_id)),
        );
        candidate.next = Some(next);
        Some(candidate)
    }
}
