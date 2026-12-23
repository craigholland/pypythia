use super::*;
use crate::profile::layout::Rect;

fn display(name: &str, x: i32, scale: f64) -> Display {
    let bounds = Rect {
        x,
        y: if x < 0 { 3 } else { 0 },
        width: (2560. * scale) as u32,
        height: (1440. * scale) as u32,
    };
    Display {
        name: name.into(),
        device: Some(format!("physical-{name}")),
        work: Rect {
            height: (1392. * scale) as u32,
            ..bounds.clone()
        },
        bounds,
        scale,
        primary: x == 0,
        usable: true,
    }
}

fn portrait() -> Display {
    let mut screen = display("portrait", -480, 1.);
    screen.bounds = Rect {
        x: -480,
        y: 0,
        width: 480,
        height: 720,
    };
    screen.work = Rect {
        height: 672,
        ..screen.bounds.clone()
    };
    screen.usable = screen.fits();
    screen
}

fn saved() -> Scene {
    let left = display("left", -2560, 1.);
    let right = display("right", 0, 1.5);
    let mut scene = Scene::default();
    for (id, section, screen) in [
        ("main", Section::Markets, &left),
        ("research-right", Section::Designer, &right),
    ] {
        let mut window = Slot::add(id.into(), screen).saved;
        window.primary = id == "main";
        window.placement.maximized = true;
        window.section = section;
        let mut view = View::default();
        view.section = section;
        scene.slots.insert(id.into(), Slot::restore(window, view));
    }
    scene
}

fn apply(scene: &mut Scene, screens: Vec<Display>) {
    scene.screens = screens;
    let existing = scene
        .slots
        .iter()
        .filter(|(_, s)| s.actual.is_some())
        .map(|(id, _)| id.clone())
        .collect::<Vec<_>>();
    scene
        .arrange(
            |id| existing.iter().any(|s| s == id),
            |_, p, _| Ok(p.clone()),
        )
        .unwrap();
}

#[test]
fn missing_primary_shares_the_only_usable_work_area_without_hiding_designer() {
    let mut scene = saved();
    let right = display("right", 0, 1.5);
    apply(&mut scene, vec![portrait(), right.clone()]);
    let main = scene.slots["main"].actual.as_ref().unwrap();
    let designer = scene.slots["research-right"].actual.as_ref().unwrap();
    assert!(!main.maximized && !designer.maximized);
    assert_eq!(main.monitor, right.name);
    assert_eq!(designer.monitor, right.name);
    assert!(main.x + main.width as i32 <= designer.x);
    assert!(designer.x + designer.width as i32 <= right.work.width as i32);
    let projection = scene.project();
    assert!(projection.windows[0].missing);
    assert!(!projection.windows[1].missing);
    assert_eq!(projection.windows[1].section, Section::Designer);
    for slot in scene.slots.values() {
        assert!(slot.actual.as_ref().unwrap().height <= right.work.height);
        assert_eq!(slot.capture().0.placement, slot.saved.placement);
    }
    assert!(!scene.dirty());
}

#[test]
fn delayed_unmaximize_during_tiling_preserves_the_assigned_maximized_slot() {
    let mut scene = saved();
    let right = display("right", 0, 1.5);
    let old = scene.slots["research-right"].saved.placement.clone();
    let tile = right.half(false).unwrap();
    scene.screens = vec![right, portrait()];
    scene.arrange(|_| true, |_, _p, _| Ok(old.clone())).unwrap();
    let designer = scene.slots.get_mut("research-right").unwrap();
    designer.observe(old.clone());
    designer.observe(tile.clone());
    designer.observe(tile);
    assert_eq!(designer.capture().0.placement, old);
    assert!(!scene.dirty());
}

#[test]
fn delayed_maximize_after_reconnect_does_not_save_the_fallback_rectangle() {
    let mut scene = saved();
    let left = display("left", -2560, 1.);
    let right = display("right", 0, 1.5);
    apply(&mut scene, vec![right.clone(), portrait()]);
    let mut intermediate = scene.slots["main"].actual.clone().unwrap();
    intermediate.maximized = false;
    intermediate.width = 1680;
    scene.screens = vec![left.clone(), right, portrait()];
    scene
        .arrange(
            |_| true,
            |id, p, _| {
                Ok(if id == "main" {
                    intermediate.clone()
                } else {
                    p.clone()
                })
            },
        )
        .unwrap();
    let main = scene.slots.get_mut("main").unwrap();
    let mut normal = main.saved.placement.clone();
    normal.maximized = false;
    for report in [intermediate.clone(), intermediate, normal.clone()] {
        main.observe(report);
        assert!(!main.dirty());
    }
    let mut settled = left.fit(main.actual.as_ref().unwrap(), true);
    settled.maximized = true;
    main.observe(settled.clone());
    main.observe(settled);
    assert_eq!(main.capture().0.placement, main.saved.placement);
    assert!(!main.dirty());

    // This is the same normal rectangle, now reported by a real user restore.
    main.observe(normal.clone());
    assert!(main.dirty());
    normal.width -= 10;
    main.observe(normal.clone());
    assert_eq!(main.capture().0.placement, normal);
    assert!(scene.dirty());
}

#[test]
fn repeated_recovery_preserves_maximized_targets_and_existing_user_edits() {
    let mut scene = saved();
    let left = display("left", -2560, 1.);
    let right = display("right", 0, 1.5);
    for _ in 0..2 {
        apply(&mut scene, vec![right.clone(), portrait()]);
        apply(&mut scene, vec![left.clone(), right.clone(), portrait()]);
        assert_eq!(scene.slots.len(), 2);
        for slot in scene.slots.values_mut() {
            assert_eq!(slot.actual.as_ref(), Some(&slot.saved.placement));
            slot.observe(slot.saved.placement.clone());
            assert!(!slot.temporary && !slot.tiled);
        }
        assert!(!scene.dirty());
    }
    let designer = scene.slots.get_mut("research-right").unwrap();
    let mut edited = designer.saved.placement.clone();
    edited.maximized = false;
    edited.x += 15;
    designer.observe(edited.clone());
    apply(&mut scene, vec![right.clone()]);
    assert!(scene.dirty());
    assert_eq!(scene.slots["research-right"].capture().0.placement, edited);
    apply(&mut scene, vec![left, right]);
    assert_eq!(scene.slots["research-right"].actual, Some(edited));
    assert!(scene.dirty());
}

#[test]
fn missing_secondary_can_be_reserved_relocated_and_restored_once() {
    let mut scene = saved();
    let left = display("left", -2560, 1.);
    let right = display("right", 0, 1.5);
    apply(&mut scene, vec![left.clone(), portrait()]);
    let secondary = scene.slots.get_mut("research-right").unwrap();
    assert!(secondary.temporary && secondary.actual.is_none());
    let relocated = left.fit(&secondary.target, true);
    secondary.placed(relocated.clone(), relocated);
    assert_eq!(secondary.capture().0.placement, secondary.saved.placement);
    assert!(!scene.dirty());
    for _ in 0..2 {
        apply(&mut scene, vec![left.clone(), right.clone(), portrait()]);
        let layout = scene.project();
        assert_eq!(layout.windows.len(), 2);
        assert_eq!(layout.windows[0].display.as_deref(), Some("left"));
        assert_eq!(layout.windows[1].display.as_deref(), Some("right"));
        assert!(!layout.dirty && !layout.windows.iter().any(|w| w.missing));
    }
}

#[test]
fn narrow_screen_keeps_both_labels_and_places_the_primary_last() {
    let mut scene = saved();
    let mut right = display("right", 0, 1.5);
    right.work.width = 1920;
    scene.screens = vec![right, portrait()];
    let mut calls = Vec::new();
    scene
        .arrange(
            |_| false,
            |id, p, _| {
                calls.push(id.to_string());
                assert!(p.maximized);
                assert_eq!(p.monitor, "right");
                Ok(p.clone())
            },
        )
        .unwrap();
    assert_eq!(calls, ["research-right", "main"]);
    assert!(!scene.dirty());
}

#[cfg(windows)]
mod monitor_identity {
    use super::*;
    use windows::Win32::Graphics::Gdi::{
        DISPLAY_DEVICEW, DISPLAY_DEVICE_ACTIVE, DISPLAY_DEVICE_ATTACHED,
    };

    fn enumerate(monitors: &[(bool, &str)]) -> Option<String> {
        placement::active_device(|index, info| {
            assert_eq!(info.cb as usize, std::mem::size_of::<DISPLAY_DEVICEW>());
            let Some(&(active, id)) = monitors.get(index as usize) else {
                return false;
            };
            info.StateFlags = DISPLAY_DEVICE_ATTACHED;
            if active {
                info.StateFlags |= DISPLAY_DEVICE_ACTIVE;
            }
            for (unit, value) in info.DeviceID.iter_mut().zip(id.encode_utf16()) {
                *unit = value;
            }
            true
        })
    }

    #[test]
    fn inactive_first_keeps_designer_on_the_remaining_monitor() {
        let mut scene = saved();
        let mut right = display("right", 0, 1.5);
        right.device = enumerate(&[(false, "physical-left"), (true, "physical-right")]);
        apply(&mut scene, vec![portrait(), right.clone()]);
        let layout = scene.project();
        assert!(layout.windows[0].missing && !layout.windows[1].missing);
        assert!(layout
            .windows
            .iter()
            .all(|row| row.display.as_deref() == Some("right")));
        let main = scene.slots["main"].actual.as_ref().unwrap();
        let designer = scene.slots["research-right"].actual.as_ref().unwrap();
        assert!(main.x + main.width as i32 <= designer.x);
        assert!(!scene.dirty());

        apply(
            &mut scene,
            vec![display("left", -2560, 1.), right, portrait()],
        );
        for slot in scene.slots.values() {
            assert_eq!(slot.actual.as_ref(), Some(&slot.saved.placement));
        }
        assert!(!scene.dirty());
    }

    #[test]
    fn active_first_and_later_active_entries_keep_their_own_ids() {
        let current = (true, "left");
        let stale = (false, "disconnected");
        for order in [vec![current, stale], vec![stale, stale, current]] {
            assert_eq!(enumerate(&order).as_deref(), Some("left"));
        }
        assert_eq!(enumerate(&[(true, ""), current]).as_deref(), Some("left"));
    }

    #[test]
    fn no_usable_active_id_does_not_revive_an_inactive_monitor() {
        assert_eq!(enumerate(&[]), None);
        assert_eq!(enumerate(&[(true, "")]), None);
        assert_eq!(enumerate(&[(true, &"x".repeat(128))]), None);
        assert_eq!(enumerate(&[(false, "left"), (true, "")]), None);
        assert_eq!(enumerate(&[(false, "right")]), None);
        let malformed = placement::active_device(|index, info| {
            info.StateFlags = DISPLAY_DEVICE_ACTIVE;
            info.DeviceID[0] = 0xd800; // Unpaired UTF-16 surrogate.
            index == 0
        });
        assert_eq!(malformed, None);
    }
}
