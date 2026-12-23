use super::*;
use std::sync::mpsc::{Receiver, Sender};
use tauri::ipc::InvokeResponseBody;

const WAIT: Duration = Duration::from_secs(5);
const TICK: Duration = Duration::from_millis(10);

// Drive real monitor and IPC code, blocking transport replies independently of the views.
fn desktop() -> (Runtime, Receiver<String>, Sender<Reply>) {
    let (requests, calls) = mpsc::channel();
    let (replies, responses) = mpsc::channel();
    let runtime = Runtime::monitor(TICK, None, move |action| {
        requests
            .send(action.to_owned())
            .map_err(|e| e.to_string())?;
        responses.recv_timeout(WAIT).map_err(|e| e.to_string())?
    })
    .unwrap();
    (runtime, calls, replies)
}

fn view(runtime: &Runtime, name: &str) -> (u32, Receiver<Value>) {
    let (send, messages) = mpsc::channel();
    let channel = Channel::new(move |body| {
        let InvokeResponseBody::Json(text) = body else {
            panic!("expected JSON")
        };
        send.send(serde_json::from_str(&text).unwrap()).unwrap();
        Ok(())
    });
    let id = channel.id();
    runtime.subscribe(name, channel, None).unwrap();
    (id, messages)
}

#[test]
fn one_open_and_serial_monitor_across_concurrent_windows_and_remounts() {
    let (runtime, calls, replies) = desktop();
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "open");
    let ((first, left), (_, right)) = thread::scope(|scope| {
        let secondary = scope.spawn(|| view(&runtime, "secondary"));
        (view(&runtime, "main"), secondary.join().unwrap())
    });
    let stopped = json!({"state":"stopped","reason":null});
    replies.send(Ok(stopped.clone())).unwrap();
    for window in [&left, &right] {
        assert_eq!(window.recv_timeout(WAIT).unwrap(), stopped);
    }
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    let (_, new) = view(&runtime, "main");
    assert_eq!(runtime.connection.lock().unwrap().views.len(), 2);
    runtime.detach("main", Some(first));
    runtime.detach("secondary", None);
    assert_eq!(new.recv_timeout(WAIT).unwrap(), stopped);
    assert_eq!(runtime.connection.lock().unwrap().views.len(), 1);
    assert!(calls.recv_timeout(TICK * 4).is_err());
    replies.send(Err("offline".into())).unwrap();
    assert_eq!(new.recv_timeout(WAIT).unwrap()["state"], "unavailable");
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    replies.send(Ok(stopped.clone())).unwrap();
    assert_eq!(new.recv_timeout(WAIT).unwrap(), stopped);
    runtime.shutdown();
    assert!(left.try_recv().is_err() && right.try_recv().is_err());
    assert!(runtime.connection.lock().unwrap().views.is_empty());
}

#[test]
fn sample_receipt_time_belongs_to_publication_and_survives_replay() {
    let (runtime, calls, replies) = desktop();
    let (_, primary) = view(&runtime, "main");
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "open");
    let sample = json!({
        "state":"running","resources":{"machine":{"utilization_percent":0}},
        "desktop_received_at_unix_ms":"1"
    });
    replies.send(Ok(sample)).unwrap();
    let published = primary.recv_timeout(WAIT).unwrap();
    let stamp = published["desktop_received_at_unix_ms"].as_str().unwrap();
    assert!(stamp.parse::<u64>().unwrap() > 1);
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    let (_, secondary) = view(&runtime, "secondary");
    assert_eq!(secondary.recv_timeout(WAIT).unwrap(), published);
    runtime.shutdown();
    replies.send(Err("done".into())).unwrap();
}

#[test]
fn late_startup_and_poll_cannot_replace_new_launch_or_explicit_stop() {
    let (runtime, calls, replies) = desktop();
    let (_, messages) = view(&runtime, "main");
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "open");
    runtime.begin().unwrap();
    assert!(runtime.begin().is_err());
    let newer = json!({"state":"running","launch":"new"});
    runtime.finish("status", Ok(newer.clone())).unwrap();
    replies
        .send(Ok(json!({"state":"running","launch":"old"})))
        .unwrap();
    assert_eq!(messages.recv_timeout(WAIT).unwrap(), newer);
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    runtime.begin().unwrap();
    let stopped = json!({"state":"stopped","reason":null});
    runtime.finish("stop", Ok(stopped.clone())).unwrap();
    replies.send(Err("old launch failed".into())).unwrap();
    assert_eq!(messages.recv_timeout(WAIT).unwrap(), stopped);
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    assert!(messages.try_recv().is_err());
    let (_, other) = view(&runtime, "other");
    assert_eq!(other.recv_timeout(WAIT).unwrap(), stopped);
    runtime.shutdown();
    replies.send(Ok(stopped)).unwrap();
    assert_eq!(
        calls.recv_timeout(WAIT),
        Err(mpsc::RecvTimeoutError::Disconnected)
    );
}

#[test]
fn failed_refresh_supersedes_startup_and_recovers_with_read_only_status() {
    let (runtime, calls, replies) = desktop();
    let (_, messages) = view(&runtime, "main");
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "open");
    runtime.begin().unwrap();
    runtime.finish("status", Err("offline".into())).unwrap();
    let failed = messages.recv_timeout(WAIT).unwrap();
    assert_eq!(failed, json!({"state":"unavailable","reason":"offline"}));
    replies.send(Ok(json!({"state":"new"}))).unwrap();
    assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
    let newer = json!({"state":"running","launch":"new"});
    replies.send(Ok(newer.clone())).unwrap();
    assert_eq!(messages.recv_timeout(WAIT).unwrap(), newer);
    runtime.shutdown();
}

#[test]
fn request_results_are_private_and_supersede_stale_health() {
    for action in ["receipt", "diagnose"] {
        let (runtime, calls, replies) = desktop();
        let (_, messages) = view(&runtime, "main");
        assert_eq!(calls.recv_timeout(WAIT).unwrap(), "open");
        runtime.begin().unwrap();
        replies.send(Err("late".into())).unwrap();
        assert!(calls.recv_timeout(TICK * 4).is_err());
        let receipt = json!({"checksum":"42"});
        assert_eq!(
            runtime.finish(action, Ok(receipt.clone())).unwrap(),
            receipt
        );
        assert_eq!(calls.recv_timeout(WAIT).unwrap(), "status");
        assert!(messages.try_recv().is_err());
        runtime.shutdown();
        replies.send(Err("done".into())).unwrap();
    }
}
