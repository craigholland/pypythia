use super::*;
use serde_json::{json, Value};
use std::{env, fs, path::PathBuf};
use uuid::Uuid;

struct Folder(PathBuf);

impl Folder {
    fn new() -> Self {
        let dir = env::temp_dir().join(format!("profile-{}", Uuid::new_v4()));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }

    fn open(&self) -> Store {
        Store::open(Some(self.0.clone()))
    }

    fn write(&self, value: Value) {
        fs::write(self.0.join("profile.json"), value.to_string()).unwrap();
    }

    fn read(&self) -> Value {
        serde_json::from_slice(&fs::read(self.0.join("profile.json")).unwrap()).unwrap()
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn view(section: Section) -> View {
    View {
        section,
        timeframe: Some(Timeframe::Daily),
    }
}

fn sample() -> Value {
    let mut doc = serde_json::to_value(Profile::default()).unwrap();
    let windows = doc["layout"]["windows"].as_array_mut().unwrap();
    let mut second = windows[0].clone();
    second["id"] = json!("research-right");
    second["primary"] = json!(false);
    second["placement"] =
        json!({"monitor":"display-2","x":2560,"y":0,"width":3840,"height":2160,"maximized":false});
    windows.push(second);
    doc
}

#[test]
fn navigation_survives_relaunch_and_restore_only_resets_its_own_state() {
    let dir = Folder::new();
    dir.write(sample());
    let prefs = Preferences {
        local_clock: true,
        ..Preferences::default()
    };
    let id = "1".repeat(32);
    {
        let store = dir.open();
        let placement = Placement {
            monitor: "display-1".into(),
            x: -2560,
            y: 0,
            width: 2560,
            height: 1440,
            maximized: true,
            reference: None,
        };
        store
            .apply("main", Edit::Preferences { preferences: prefs }, None)
            .unwrap();
        store
            .apply(
                "main",
                Edit::Read {
                    ids: vec![id.clone(), id.clone()],
                },
                None,
            )
            .unwrap();
        store
            .apply(
                "research-right",
                Edit::Navigate {
                    view: view(Section::Designer),
                },
                None,
            )
            .unwrap();
        store
            .apply(
                "main",
                Edit::Save {
                    view: view(Section::Markets),
                },
                Some({
                    let mut capture = store.records().unwrap();
                    capture[0].0.placement = placement;
                    capture
                }),
            )
            .unwrap();
        let saved = dir.read()["layout"].clone();
        assert_ne!(saved["id"], "initial");
        assert_eq!(saved["windows"][0]["placement"]["x"], -2560);
        assert_eq!(saved["windows"][1]["placement"]["monitor"], "display-2");
        assert_eq!(saved["windows"][1]["section"], "Expression Designer");
        store
            .apply(
                "research-right",
                Edit::Navigate {
                    view: view(Section::Results),
                },
                None,
            )
            .unwrap();
        assert_eq!(dir.read()["layout"], saved);
        assert!(store
            .apply("research-right", Edit::Restore {}, None)
            .is_err());
        assert!(store.apply("missing", Edit::Load {}, None).is_err());
    }
    {
        let store = dir.open();
        let right = store.apply("research-right", Edit::Load {}, None).unwrap();
        assert_eq!(right.saved, Section::Designer);
        assert_eq!(right.view, view(Section::Results));
        let left = store.apply("main", Edit::Restore {}, None).unwrap();
        assert_eq!(left.view.section, Section::Markets);
        assert_eq!(left.view.timeframe, None);
    }
    {
        let store = dir.open();
        assert_eq!(
            store
                .apply("research-right", Edit::Load {}, None)
                .unwrap()
                .view
                .section,
            Section::Designer
        );
        let original = dir.read();
        assert!(store
            .apply("main", Edit::Defaults { confirmed: false }, None)
            .is_err());
        assert_eq!(dir.read(), original);
        store
            .apply("main", Edit::Defaults { confirmed: true }, None)
            .unwrap();
    }
    let store = dir.open();
    let current = store.apply("main", Edit::Load {}, None).unwrap();
    assert_eq!(current.preferences, prefs);
    assert_eq!(current.view, View::default());
    assert_eq!(dir.read()["read_ids"], json!([id]));
    assert_eq!(dir.read()["layout"]["windows"].as_array().unwrap().len(), 1);
}

#[test]
fn obsolete_or_malformed_sessions_are_local_to_the_bad_override() {
    let dir = Folder::new();
    let mut doc = sample();
    doc["session"] = json!({"layout_id":"initial","windows":{
        "main":view(Section::Markets), "research-right":{"section":"Removed"},"removed":view(Section::Indicators)
    }});
    dir.write(doc.clone());
    {
        let store = dir.open();
        assert_eq!(
            store.apply("main", Edit::Load {}, None).unwrap().view,
            view(Section::Markets)
        );
        assert_eq!(
            store
                .apply("research-right", Edit::Load {}, None)
                .unwrap()
                .view,
            View::default()
        );
        assert!(store.apply("removed", Edit::Load {}, None).is_err());
    }
    doc["session"]["layout_id"] = json!("retired");
    dir.write(doc);
    let store = dir.open();
    store
        .apply(
            "research-right",
            Edit::Navigate {
                view: view(Section::Results),
            },
            None,
        )
        .unwrap();
    assert_eq!(
        store.apply("main", Edit::Load {}, None).unwrap().view,
        View::default()
    );
    assert_eq!(
        dir.read()["session"]["windows"].as_object().unwrap().len(),
        1
    );
}

#[test]
fn interrupted_and_failed_writes_preserve_a_recoverable_document() {
    let dir = Folder::new();
    let backup = dir.0.join("previous.json");
    {
        let store = dir.open();
        store
            .apply(
                "main",
                Edit::Navigate {
                    view: view(Section::Experiments),
                },
                None,
            )
            .unwrap();
        fs::create_dir(&backup).unwrap(); // force replacement failure with a real filesystem
        let saved = dir.read();
        let attempt = || {
            store.apply(
                "main",
                Edit::Preferences {
                    preferences: Preferences {
                        local_clock: true,
                        ..Preferences::default()
                    },
                },
                None,
            )
        };
        assert!(attempt().is_err());
        assert_eq!(dir.read(), saved);
        assert!(
            !store
                .apply("main", Edit::Load {}, None)
                .unwrap()
                .preferences
                .local_clock
        );
        fs::remove_dir(&backup).unwrap();
        assert!(attempt().unwrap().preferences.local_clock);
        assert!(dir.open().apply("main", Edit::Restore {}, None).is_err());
    }
    fs::write(dir.0.join("unfinished.tmp"), b"{").unwrap();
    assert!(
        dir.open()
            .apply("main", Edit::Load {}, None)
            .unwrap()
            .preferences
            .local_clock
    );
    let good = fs::read(&backup).unwrap();
    fs::write(dir.0.join("profile.json"), b"{").unwrap();
    let store = dir.open();
    let recovered = store.apply("main", Edit::Load {}, None).unwrap();
    assert_eq!(recovered.view, view(Section::Experiments));
    assert!(recovered.warning.is_some());
    store.apply("main", Edit::Restore {}, None).unwrap();
    assert_eq!(fs::read(&backup).unwrap(), good);
}

#[test]
fn unsupported_profiles_are_protected_even_with_an_older_backup() {
    let dir = Folder::new();
    let current = dir.0.join("profile.json");
    let mut newer = sample();
    newer["layout"]["version"] = json!(2);
    for data in [
        b"{".to_vec(),
        br#"{"version":2}"#.to_vec(),
        newer.to_string().into_bytes(),
    ] {
        if data.len() > 1 {
            fs::write(dir.0.join("previous.json"), sample().to_string()).unwrap();
        }
        fs::write(&current, &data).unwrap();
        let store = dir.open();
        let state = store.apply("main", Edit::Load {}, None).unwrap();
        assert!(state.warning.is_some());
        assert!(store
            .apply(
                "main",
                Edit::Navigate {
                    view: view(Section::Markets)
                },
                None
            )
            .is_err());
        assert_eq!(fs::read(&current).unwrap(), data);
    }
}

#[test]
fn profile_and_runtime_do_not_share_a_tree_or_ownership() {
    let root = Folder::new();
    let runtime = root.0.join("Runtime");
    let profile = root.0.join("Profile");
    fs::create_dir(&runtime).unwrap();
    for candidate in [
        runtime.clone(),
        runtime.join("nested"),
        root.0.clone(),
        PathBuf::from("relative"),
    ] {
        assert!(separate_directory(candidate, [runtime.clone()].into_iter()).is_none());
    }
    let location = separate_directory(profile.clone(), [runtime.clone()].into_iter()).unwrap();
    Store::open(Some(location))
        .apply(
            "main",
            Edit::Navigate {
                view: view(Section::Results),
            },
            None,
        )
        .unwrap();
    fs::remove_dir(&runtime).unwrap();
    fs::create_dir(&runtime).unwrap();
    fs::write(runtime.join("state"), b"stopped").unwrap();
    assert_eq!(
        Store::open(Some(profile.clone()))
            .apply("main", Edit::Load {}, None)
            .unwrap()
            .view
            .section,
        Section::Results
    );
    fs::remove_dir_all(profile).unwrap();
    assert_eq!(fs::read(runtime.join("state")).unwrap(), b"stopped");
}

#[test]
fn native_boundary_rejects_arbitrary_sections_paths_and_read_ids() {
    for change in [
        json!({"action":"load","path":"bad"}),
        json!({"action":"defaults"}),
        json!({"action":"navigate","view":{"section":"Trade"}}),
        json!({"action":"navigate","view":{"section":"Markets","timeframe":"unlisted"}}),
    ] {
        assert!(serde_json::from_value::<Edit>(change).is_err());
    }
    let dir = Folder::new();
    let store = dir.open();
    assert!(store
        .apply(
            "main",
            Edit::Read {
                ids: vec!["not-an-id".into()]
            },
            None
        )
        .is_err());
    let initial = store.apply("main", Edit::Load {}, None).unwrap();
    assert_eq!(
        serde_json::to_value(initial).unwrap(),
        json!({
            "saved":"Overview","view":{"section":"Overview","timeframe":null},
            "preferences":{"sunday_first":false,"month_first":false,"twelve_hour":false,"local_clock":false},
            "warning":null,"read_ids":[]
        })
    );
}
