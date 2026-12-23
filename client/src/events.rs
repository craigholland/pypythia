//! Authenticated operational history. A failed read never yields a new cursor.
use super::{conflict, for_launch, probe, runtime_root, state, valid_id, wire, Result};
use serde::Serialize;
use std::{collections::HashSet, env};

pub use wire::{runtime_event_page::Gap, RuntimeCursor, RuntimeEvent, RuntimeEventPage};

#[derive(Debug, Serialize)]
pub struct Batch {
    #[serde(flatten)]
    pub page: RuntimeEventPage,
    pub history_incomplete: bool,
}

const INVALID: &str = "Invalid event page. History incomplete. Retain the previous cursor.";
const UNAVAILABLE: &str = "Event history unavailable or incomplete. Retain the previous cursor.";

/// The host lacks the feed capability or does not implement the advertised RPC.
#[derive(Debug)]
pub struct Unsupported;

impl std::fmt::Display for Unsupported {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("This backend does not support runtime events.")
    }
}

impl std::error::Error for Unsupported {}

fn valid_code(s: &str) -> bool {
    s.len() <= 128
        && s.bytes().enumerate().all(|(i, b)| {
            b.is_ascii_alphanumeric() || b == b'_' || (i > 0 && matches!(b, b'.' | b'-'))
        })
}

/// Check safe event content on both transport and local cache boundaries.
/// Sequence and generation belong to the enclosing page.
pub fn valid_content(event: &RuntimeEvent) -> bool {
    valid_id(&event.event_id)
        && event.occurred_at_unix_ms > 0
        && (event.launch.is_empty() || valid_id(&event.launch))
        && matches!(
            event.component.as_str(),
            "supervisor" | "backend" | "worker" | "provider" | "journal"
        )
        && valid_code(&event.reason_code)
        && valid_code(&event.worker_type)
}

fn validate(page: &RuntimeEventPage, limit: u32, after: Option<&RuntimeCursor>) -> Result<()> {
    let gap = Gap::try_from(page.gap).map_err(|_| INVALID)?;
    let next = page.next.as_ref().ok_or(INVALID)?;
    let replaced = after.is_some_and(|old| old.generation != next.generation);
    if !valid_id(&next.generation)
        || replaced != (gap == Gap::Replaced)
        || page.events.len() > limit as usize
        || (page.events.is_empty() && page.has_more)
    {
        return Err(INVALID.into());
    }
    let mut last = after.filter(|_| !replaced).map(|old| old.sequence);
    let mut seen = HashSet::new();
    for event in &page.events {
        if event.sequence == 0
            || last.is_some_and(|n| {
                event.sequence <= n || (gap == Gap::None && event.sequence != n + 1)
            })
            || !valid_content(event)
            || !seen.insert(&event.event_id)
        {
            return Err(INVALID.into());
        }
        last = Some(event.sequence);
    }
    if let Some(n) = last {
        let rebased = page.events.is_empty() && gap == Gap::Expired && next.sequence >= n;
        if next.sequence != n && !rebased {
            return Err(INVALID.into());
        }
    }
    Ok(())
}

/// Fetch one page for the observed launch. Never start a runtime, repair locks,
/// write local state or acknowledge delivery. Retry with the same cursor on error.
pub async fn read(limit: u32, after: Option<RuntimeCursor>) -> Result<Batch> {
    if !(1..=256).contains(&limit) || after.as_ref().is_some_and(|c| !valid_id(&c.generation)) {
        return Err("Expected a limit of 1–256 and an optional valid event cursor.".into());
    }
    let dir = runtime_root()?;
    let info = state(&dir)?;
    if info["state"] != "running" {
        return Err("Runtime is not running. Check read-only status for confirmed transitions and history warnings.".into());
    }
    let launch = info["launch"]
        .as_str()
        .filter(|id| valid_id(id))
        .ok_or(UNAVAILABLE)?;
    let configured = env::var("ENABLE_PYTHIA_CORE").unwrap_or_else(|_| "false".into());
    let (mut client, health) = probe(&dir).await.map_err(|_| UNAVAILABLE)?;
    if let Some(reason) = conflict(&health, &configured, launch) {
        return Err(reason.into());
    }
    // Availability describes the last observation. Retry through the read-only
    // route even when the previous attempt failed during writer contention.
    let feed = health.event_feed.ok_or(Unsupported)?;
    let request = wire::RuntimeEventRequest {
        limit,
        after: after.clone(),
    };
    let page = client
        .get_runtime_events(for_launch(&dir, request, launch)?)
        .await
        .map_err(|err| -> Box<dyn std::error::Error + Send + Sync> {
            match err.code() {
                tonic::Code::Unimplemented => Box::new(Unsupported),
                tonic::Code::OutOfRange => "Event cursor ahead of journal.".into(),
                tonic::Code::InvalidArgument => "Invalid runtime event request.".into(),
                tonic::Code::FailedPrecondition => "Backend launch changed. Refresh status.".into(),
                _ => UNAVAILABLE.into(),
            }
        })?
        .into_inner();
    let current = state(&dir)?;
    if current["state"] != "running" || current["launch"] != launch {
        return Err("Backend launch changed. Refresh status.".into());
    }
    validate(&page, limit, after.as_ref())?;
    let history_incomplete = page.gap != Gap::None as i32
        || feed.history_incomplete
        || info["history_incomplete"] == true
        || current["history_incomplete"] == true
        || dir
            .join("State/history-incomplete")
            .try_exists()
            .unwrap_or(true);
    Ok(Batch {
        page,
        history_incomplete,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use prost::Message;

    fn page() -> RuntimeEventPage {
        serde_json::from_str(include_str!("../../contracts/fixtures/runtime-events.json")).unwrap()
    }

    #[test]
    fn validates_cursor_progress_without_losing_precision() {
        let mut sample = page();
        let mut before = sample.next.clone().unwrap();
        before.sequence -= 2;
        sample.events[0].kind = 999;
        let wire = RuntimeEventPage::decode(sample.encode_to_vec().as_slice()).unwrap();
        assert!(validate(&wire, 2, Some(&before)).is_ok());
        assert!(validate(&wire, 1, None).is_err());
        let json = serde_json::to_value(Batch {
            page: wire,
            history_incomplete: false,
        })
        .unwrap();
        assert_eq!(json["events"][0]["sequence"], "9007199254740993");
        assert_eq!(json["events"][0]["kind"], 999);
        assert_eq!(json["next"]["sequence"], "9007199254740994");
        assert_eq!(json["history_incomplete"], false);

        before.sequence = u64::MAX;
        before.generation = "f".repeat(32);
        assert!(validate(&sample, 2, Some(&before)).is_err());
        sample.gap = Gap::Replaced as i32;
        assert!(validate(&sample, 2, Some(&before)).is_ok());
        assert!(validate(&sample, 2, None).is_err());
        before.generation = sample.next.as_ref().unwrap().generation.clone();
        assert!(validate(&sample, 2, Some(&before)).is_err());
    }

    #[test]
    fn rejects_unknown_gaps_malformed_context_and_skipped_or_repeated_events() {
        let corruptions: &[fn(&mut RuntimeEventPage)] = &[
            |p| p.gap = 99,
            |p| p.next = None,
            |p| p.next.as_mut().unwrap().sequence += 1,
            |p| p.events[1].event_id = p.events[0].event_id.clone(),
            |p| p.events[1].sequence = p.events[0].sequence,
            |p| p.events[0].event_id.clear(),
            |p| p.events[0].occurred_at_unix_ms = 0,
            |p| p.events[0].launch = "stale".into(),
            |p| p.events[0].component = "bad".into(),
            |p| p.events[0].reason_code = "path/private".into(),
            |p| p.events[0].worker_type = "a".repeat(129),
            |p| p.events.clear(),
        ];
        for mutate in corruptions {
            let mut sample = page();
            mutate(&mut sample);
            assert!(validate(&sample, 2, None).is_err());
        }
        let mut sample = page();
        let mut before = sample.next.clone().unwrap();
        assert!(validate(&sample, 2, Some(&before)).is_err());
        before.sequence -= 3;
        assert!(validate(&sample, 2, Some(&before)).is_err());
        sample.events.clear();
        sample.has_more = false;
        assert!(validate(&sample, 2, Some(&before)).is_err());
        sample.gap = Gap::Expired as i32;
        assert!(validate(&sample, 2, Some(&before)).is_ok());
        before.sequence = u64::MAX;
        assert!(validate(&sample, 2, Some(&before)).is_err());
    }
}
