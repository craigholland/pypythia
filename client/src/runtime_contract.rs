//! Public fixtures exercise the generated Rust codec and the native JSON surface.
use super::wire::{Health, RuntimeCursor, RuntimeEvent, RuntimeEventPage};
use prost::Message;
use serde_json::{json, Value};

#[test]
fn health_crosses_both_codecs_without_inventing_samples() {
    let json: Value =
        serde_json::from_str(include_str!("../../contracts/fixtures/health-mixed.json")).unwrap();
    let health: Health = serde_json::from_value(json.clone()).unwrap();
    let mut decoded = Health::decode(health.encode_to_vec().as_slice()).unwrap();
    assert_eq!(serde_json::to_value(&decoded).unwrap(), json);
    let job = decoded.resources.as_mut().unwrap().job.as_mut().unwrap();
    assert_eq!(job.memory_used_bytes, None);
    job.memory_used_bytes = Some(u64::MAX);
    let view = serde_json::to_value(&decoded).unwrap();
    assert_eq!(
        view["resources"]["job"]["memory_used_bytes"],
        u64::MAX.to_string()
    );
    assert_eq!(serde_json::from_value::<Health>(view).unwrap(), decoded);
}

#[test]
fn runtime_observations_are_exact_and_bound_to_the_returning_launch() {
    let mut reply: Health =
        serde_json::from_str(include_str!("../../contracts/fixtures/health-mixed.json")).unwrap();
    let launch = reply.launch.clone();
    let state = json!({"state":"running","launch":launch});
    let view = |reply| super::health_view(reply, "true", &launch, &state).unwrap();
    let job = reply.resources.as_mut().unwrap().job.as_mut().unwrap();
    job.memory_used_bytes = Some(u64::MAX);
    job.utilization_percent = Some(f64::NAN);
    let captured = Health::decode(reply.encode_to_vec().as_slice()).unwrap();
    let projection = view(captured);
    let samples = &projection["resources"];
    assert_eq!(samples["job"]["memory_used_bytes"], u64::MAX.to_string());
    assert_eq!(samples["machine"]["memory_used_bytes"], "0");
    assert_eq!(samples["machine"]["utilization_percent"], 0.0);
    assert!(samples["job"]["utilization_percent"].is_null());
    assert!(samples["gpu"].is_null());
    let newer = json!({"state":"running","launch":"replacement"});
    let stale = super::health_view(reply.clone(), "true", &launch, &newer).unwrap();
    assert_eq!(stale["state"], "conflict");
    assert!(stale.get("resources").is_none());
    reply
        .resources
        .as_mut()
        .unwrap()
        .job
        .as_mut()
        .unwrap()
        .observed_at_unix_ms = -1;
    assert!(view(reply.clone())["resources"]["job"].is_null());
    reply.launch = "older".into();
    assert!(view(reply).get("resources").is_none());
}

#[test]
fn only_new_requests_require_current_availability() {
    use super::{validate_inputs, validate_new_executor};
    let mut health: Health =
        serde_json::from_str(include_str!("../../contracts/fixtures/health-mixed.json")).unwrap();
    let key = "example-batch";
    assert!(validate_inputs(key, &health.dataset).is_ok());
    assert!(validate_new_executor(&health, key).is_err());
    health.worker_catalog.as_mut().unwrap().types[2].available = true;
    assert!(validate_new_executor(&health, key).is_ok());
    health.provider_ready = false;
    assert!(validate_new_executor(&health, key).is_err());
    health.provider_ready = true;
    let entry = &mut health.worker_catalog.as_mut().unwrap().types[2];
    entry.requirements.as_mut().unwrap().gpu_slots = 1;
    assert!(validate_new_executor(&health, key).is_err());
    health.worker_catalog = None;
    assert!(validate_new_executor(&health, key).is_err());
    assert!(validate_new_executor(&health, "cpu").is_ok());
    for invalid in ["../worker", "C:\\worker.exe", "", "-flag", &"a".repeat(129)] {
        assert!(validate_inputs(invalid, &health.dataset).is_err());
    }
}

#[test]
fn future_events_and_large_cursors_survive_the_native_boundary() {
    let page = RuntimeEventPage {
        next: Some(RuntimeCursor {
            generation: "a".repeat(32),
            sequence: u64::MAX,
        }),
        events: vec![RuntimeEvent {
            sequence: u64::MAX,
            kind: 999,
            severity: 998,
            occurred_at_unix_ms: 1_797_984_000_000,
            ..Default::default()
        }],
        ..Default::default()
    };
    let received = RuntimeEventPage::decode(page.encode_to_vec().as_slice()).unwrap();
    let mut view = serde_json::to_value(received).unwrap();
    assert_eq!(view["events"][0]["sequence"], u64::MAX.to_string());
    assert_eq!(view["next"]["sequence"], u64::MAX.to_string());
    assert_eq!(view["events"][0]["occurred_at_unix_ms"], "1797984000000");
    assert_eq!(
        serde_json::from_value::<RuntimeEventPage>(view.clone()).unwrap(),
        page
    );
    for invalid in [
        json!(42),
        json!("-1"),
        json!("01"),
        json!("18446744073709551616"),
    ] {
        view["next"]["sequence"] = invalid;
        assert!(serde_json::from_value::<RuntimeEventPage>(view.clone()).is_err());
    }
}
