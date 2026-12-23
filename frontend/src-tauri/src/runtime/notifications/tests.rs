use super::*;
use crate::runtime::archive::RETENTION;
use events::{Gap, RuntimeEventPage};
use serde_json::json;
use std::{fs, os::windows::fs::OpenOptionsExt, path::PathBuf};
use tauri::ipc::InvokeResponseBody;
use uuid::Uuid;

const NOW: i64 = 1_800_000_000_000;
struct Directory(PathBuf);

impl Directory {
    fn new() -> Self {
        let dir = std::env::temp_dir().join(Uuid::new_v4().to_string());
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
}
impl Drop for Directory {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn running() -> Value {
    json!({"state":"running","launch":"a".repeat(32),"event_feed":{"available":true,"history_incomplete":false}})
}

fn sample() -> RuntimeEventPage {
    serde_json::from_str(include_str!(
        "../../../../../contracts/fixtures/runtime-events.json"
    ))
    .unwrap()
}

fn batch(page: RuntimeEventPage) -> pythia_client::Result<Batch> {
    Ok(Batch {
        history_incomplete: page.gap != 0,
        page,
    })
}

#[test]
fn failed_file_swap_interruption_and_lost_response_retry_exact_saved_position() {
    let dir = Directory::new();
    let root = Some(dir.0.as_path());
    let mut delivery = Delivery::default();
    delivery.observe(&running(), NOW);
    let page = sample();
    let after = page.next.clone();
    assert_eq!(
        delivery.poll(root, NOW, |cursor| {
            assert!(cursor.is_none());
            batch(page)
        }),
        Duration::ZERO
    );
    let saved = dir.0.join("notifications.json");
    let initial = fs::read(&saved).unwrap();
    fs::write(dir.0.join("abandoned.tmp"), b"{").unwrap();
    let mut reopened = Delivery::default();
    reopened.observe(&running(), NOW);
    reopened.poll(root, NOW, |cursor| {
        assert_eq!(cursor, after);
        Err("lost reply".into())
    });
    assert!(reopened.inbox.status == Status::Unavailable);
    let mut next = sample();
    next.has_more = false;
    next.next.as_mut().unwrap().sequence += 2;
    for e in &mut next.events {
        e.event_id = format!("{:032x}", e.sequence);
        e.sequence += 2;
    }
    let held = fs::File::options()
        .read(true)
        .share_mode(1)
        .open(&saved)
        .unwrap();
    reopened.poll(root, NOW, |cursor| {
        assert_eq!(cursor, after);
        batch(next.clone())
    });
    assert!(reopened.inbox.storage_failed);
    assert_eq!(reopened.inbox.history.next, after);
    assert_eq!(reopened.inbox.history.events.len(), 2);
    assert_eq!(fs::read(&saved).unwrap(), initial);
    drop(held);
    reopened.poll(root, NOW, |cursor| {
        assert_eq!(cursor, after);
        batch(next.clone())
    });
    assert!(!reopened.inbox.storage_failed);
    let saved = Archive::load(&dir.0).unwrap();
    assert_eq!(saved.next, next.next);
    assert_eq!(saved.events.len(), 4);
}

#[test]
fn confirmed_offline_identity_survives_broken_storage_and_moves_to_its_journal_position() {
    let dir = Directory::new();
    let path = dir.0.join("notifications.json");
    fs::write(&path, b"{").unwrap();
    let root = Some(dir.0.as_path());
    let mut delivery = Delivery::default();
    let page = sample();
    let event = &page.events[0];
    let mut status = json!({"state":"unavailable","history_incomplete":true,
        "transition":{"event_id":event.event_id,"launch":event.launch,
        "kind":"backend_stopped","occurred_at_unix_ms":NOW.to_string()}});
    delivery.observe(&status, NOW);
    assert!(delivery.inbox.history.events.is_empty() && delivery.inbox.incomplete);
    status["state"] = json!("stopped");
    for _ in 0..2 {
        delivery.observe(&status, NOW);
        delivery.poll(root, NOW, |_| panic!("offline read"));
        assert_eq!(delivery.inbox.history.events.len(), 1);
        assert!(delivery.inbox.storage_failed && delivery.inbox.history.next.is_none());
    }
    assert_eq!(fs::read(&path).unwrap(), b"{");
    fs::remove_file(path).unwrap();
    delivery.poll(root, NOW, |_| panic!("offline read"));
    assert!(Archive::load(&dir.0).unwrap().events[0]
        .generation
        .is_none());
    delivery.observe(&running(), NOW);
    delivery.poll(root, NOW, |_| batch(page.clone()));
    let saved = Archive::load(&dir.0).unwrap();
    assert_eq!(saved.events.len(), 2);
    assert_eq!(&saved.events[0].event, event);
    assert!(saved.events[0].generation.is_some());
}

#[test]
fn expiry_preserves_survivors_cursor_and_exact_gap_then_rebases_generation() {
    let mut page = sample();
    let mut history = Archive::default().receive(page.clone(), NOW).unwrap();
    let position = history.next.clone();
    assert!(!history.expire(NOW + RETENTION));
    assert!(history.expire(NOW + RETENTION + 1));
    assert!(history.events.is_empty());
    assert_eq!(history.next, position);
    page.gap = Gap::Expired as i32;
    page.events[0].sequence += 2;
    page.events[1].sequence += 4;
    page.next.as_mut().unwrap().sequence += 4;
    history = history.receive(page.clone(), NOW).unwrap();
    assert_eq!(history.events.len(), 2);
    let json = serde_json::to_value(&history).unwrap();
    assert_eq!(json["missing"][0]["first"], "9007199254740996");
    assert_eq!(json["missing"][0]["last"], "9007199254740997");
    let mut empty = page.clone();
    empty.events.clear();
    empty.has_more = false;
    empty.next.as_mut().unwrap().sequence += 4;
    history = history.receive(empty, NOW).unwrap();
    assert_eq!(history.missing.len(), 2);
    page.gap = Gap::Replaced as i32;
    page.next.as_mut().unwrap().generation = "e".repeat(32);
    for (i, e) in page.events.iter_mut().enumerate() {
        e.event_id = format!("{i:032x}");
    }
    history = history.receive(page, NOW).unwrap();
    assert!(history.replaced_at.is_some() && history.expired_at.is_some());
    assert_eq!(history.events.len(), 4);
    assert_eq!(
        history.events[0].event.sequence,
        history.events[2].event.sequence
    );
    assert_ne!(history.events[0].generation, history.events[2].generation);
    assert!(history.expire(NOW + RETENTION + 1));
    assert!(history.replaced_at.is_none() && history.expired_at.is_none());
    assert!(history.missing.is_empty() && history.next.is_some());
}

#[test]
fn unsupported_or_unavailable_keeps_cursor_and_backs_off_then_drains() {
    let dir = Directory::new();
    let root = Some(dir.0.as_path());
    let mut delivery = Delivery::default();
    delivery.observe(&json!({"state":"running"}), NOW);
    delivery.poll(root, NOW, |_| panic!("no capability"));
    assert!(delivery.inbox.status == Status::Unsupported);
    let mut status = running();
    status["event_feed"]["available"] = json!(false);
    delivery.observe(&status, NOW);
    let mut backoff = POLL;
    for seconds in [2, 4, 8, 16, 32, 32] {
        let cadence = delivery.poll(root, NOW, |after| {
            assert!(after.is_none());
            Err(events::Unsupported.into())
        });
        assert!(delivery.inbox.status == Status::Unsupported);
        assert_eq!(
            delivery.next_delay(cadence, &mut backoff),
            Duration::from_secs(seconds)
        );
    }
    let cadence = delivery.poll(root, NOW, |_| batch(sample()));
    assert_eq!(delivery.next_delay(cadence, &mut backoff), Duration::ZERO);
    assert_eq!(backoff, POLL);
}

fn listen(tx: &Sender<Message>, name: &str, id: u32) -> Receiver<Value> {
    let (send, rx) = mpsc::channel();
    let channel = Channel::new(move |body| {
        let InvokeResponseBody::Json(text) = body else {
            panic!("expected JSON")
        };
        send.send(serde_json::from_str(&text).unwrap()).unwrap();
        Ok(())
    });
    tx.send(Message::Attach(name.into(), id, channel)).unwrap();
    rx
}

#[test]
fn two_windows_and_remount_share_one_reader_and_replay_without_a_new_poll() {
    let dir = Directory::new();
    let (tx, rx) = mpsc::channel();
    let (reads, calls) = mpsc::channel();
    let worker = thread::spawn(move || {
        run(rx, Some(&dir.0), |cursor| {
            reads.send(cursor).unwrap();
            let mut page = sample();
            for e in &mut page.events {
                e.occurred_at_unix_ms = now();
            }
            page.has_more = false;
            batch(page)
        })
    });
    let a = listen(&tx, "main", 1);
    let b = listen(&tx, "secondary", 2);
    tx.send(Message::Observe(running())).unwrap();
    let current = |messages: &Receiver<Value>| loop {
        let value = messages.recv_timeout(Duration::from_secs(5)).unwrap();
        if value["status"] == "current" {
            break value;
        }
    };
    assert!(calls
        .recv_timeout(Duration::from_secs(5))
        .unwrap()
        .is_none());
    let expected = current(&a);
    assert_eq!(current(&b), expected);
    let reloaded = listen(&tx, "main", 3);
    tx.send(Message::Detach("main".into(), Some(1))).unwrap();
    assert_eq!(current(&reloaded), expected);
    tx.send(Message::Observe(json!({"state":"stopped","reason":null})))
        .unwrap();
    assert_eq!(
        reloaded.recv_timeout(Duration::from_secs(5)).unwrap()["status"],
        "offline"
    );
    drop(tx);
    worker.join().unwrap();
    assert!(calls.try_recv().is_err());
}
