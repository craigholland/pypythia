use super::*;
fn display(name: &str, x: i32, y: i32, scale: f64) -> Display {
    let bounds = Rect {
        x,
        y,
        width: (2560. * scale) as u32,
        height: (1440. * scale) as u32,
    };
    Display {
        name: name.into(),
        device: Some(format!("physical-{name}")),
        primary: x == 0,
        scale,
        work: Rect {
            height: (1392. * scale) as u32,
            ..bounds.clone()
        },
        bounds,
        usable: true,
    }
}

#[test]
fn physical_bounds_keep_logical_size_and_use_the_work_area() {
    let left = display("left", -2560, 3, 1.);
    let right = display("right", 0, 0, 1.5);
    let mut p = Slot::add("test".into(), &left).target;
    assert_eq!((p.x, p.y, p.width, p.height), (-1920, 299, 1280, 800));
    let other = right.fit(&p, false);
    assert_eq!(
        (other.x, other.y, other.width, other.height),
        (960, 444, 1920, 1200)
    );
    assert_eq!(left.fit(&other, false), p);
    p.x = i32::MAX;
    p.y = i32::MAX;
    let corner = left.fit(&p, false);
    assert_eq!((corner.x, corner.y), (-1280, 595));
    p.width = u32::MAX;
    p.height = u32::MAX;
    let full = left.fit(&p, false);
    assert_eq!((full.width, full.height), (2560, 1392));
    let mut portrait = display("small", -2560, 1443, 1.);
    portrait.work.width = 480;
    portrait.work.height = 672;
    assert!(!portrait.fits());
}

#[test]
fn a_reused_windows_name_does_not_replace_the_original_assignment() {
    let left = display("left", -2560, 3, 1.);
    let right = display("right", 0, 0, 1.5);
    let mut renamed = left.clone();
    renamed.name = right.name.clone();
    let window = Slot::add("secondary".into(), &right).saved;
    let original = window.placement.clone();
    let mut slot = Slot::restore(window, View::default());
    assert!(assigned(&[renamed], &original).is_none());
    slot.temporary = true;
    slot.observe(left.fit(&original, true));
    assert!(!slot.dirty());
    assert_eq!(slot.capture().0.placement, original);
    assert_eq!(assigned(&[left, right.clone()], &slot.target), Some(&right));
}
