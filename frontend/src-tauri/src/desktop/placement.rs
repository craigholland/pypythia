//! Windows monitor discovery and physical Tauri placement. Never change display settings.
use super::Result;
use crate::profile::{
    layout::{Display, Rect},
    Placement,
};
use tauri::{
    AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};
#[cfg(windows)]
use windows::Win32::Graphics::Gdi::{DISPLAY_DEVICEW, DISPLAY_DEVICE_ACTIVE};

#[cfg(windows)]
fn device(name: &str) -> Option<String> {
    use windows::{
        core::HSTRING,
        Win32::{
            Graphics::Gdi::EnumDisplayDevicesW,
            UI::WindowsAndMessaging::EDD_GET_DEVICE_INTERFACE_NAME,
        },
    };
    let adapter = HSTRING::from(name);
    active_device(|index, info| {
        // SAFETY: the adapter string and initialized output buffer live for this call.
        unsafe { EnumDisplayDevicesW(&adapter, index, info, EDD_GET_DEVICE_INTERFACE_NAME) }
            .as_bool()
    })
}

#[cfg(windows)]
pub(super) fn active_device(
    mut read_monitor: impl FnMut(u32, &mut DISPLAY_DEVICEW) -> bool,
) -> Option<String> {
    // After a disconnect, Windows can still list an attached but inactive
    // monitor before the one driving this display.
    for index in 0..=u32::MAX {
        let mut info = DISPLAY_DEVICEW {
            cb: std::mem::size_of::<DISPLAY_DEVICEW>() as u32,
            ..Default::default()
        };
        if !read_monitor(index, &mut info) {
            break;
        }
        if !info.StateFlags.contains(DISPLAY_DEVICE_ACTIVE) {
            continue;
        }
        let Some(end) = info.DeviceID.iter().position(|&c| c == 0) else {
            continue;
        };
        if let Ok(id) = String::from_utf16(&info.DeviceID[..end]) {
            if !id.is_empty() {
                return Some(id);
            }
        }
    }
    None
}

#[cfg(not(windows))]
fn device(_: &str) -> Option<String> {
    None
}

pub fn screens(app: &AppHandle) -> Result<Vec<Display>> {
    let primary = app.primary_monitor()?.and_then(|m| m.name().cloned());
    let mut screens = Vec::new();
    for monitor in app.available_monitors()? {
        let Some(name) = monitor.name().cloned() else {
            continue;
        };
        let work = monitor.work_area();
        if work.size.width == 0 || work.size.height == 0 {
            continue;
        }
        let mut screen = Display {
            primary: Some(&name) == primary.as_ref(),
            device: device(&name),
            name,
            bounds: Rect {
                x: monitor.position().x,
                y: monitor.position().y,
                width: monitor.size().width,
                height: monitor.size().height,
            },
            work: Rect {
                x: work.position.x,
                y: work.position.y,
                width: work.size.width,
                height: work.size.height,
            },
            scale: monitor.scale_factor(),
            usable: false,
        };
        screen.usable = screen.fits();
        screens.push(screen);
    }
    screens.sort_by_key(|s| (s.bounds.x, s.bounds.y));
    if screens.is_empty() {
        return Err("No usable display was reported by Windows.".into());
    }
    if !screens.iter().any(|s| s.usable) {
        let main = screens.iter().position(|s| s.primary).unwrap_or(0);
        screens[main].usable = true;
    }
    Ok(screens)
}

pub fn read(w: &WebviewWindow, screens: &[Display], previous: &Placement) -> Result<Placement> {
    if w.is_minimized()? {
        return Ok(previous.clone());
    }
    let name = w.current_monitor()?.and_then(|m| m.name().cloned());
    let screen = screens
        .iter()
        .find(|s| Some(&s.name) == name.as_ref())
        .ok_or("Display changed. Refresh Displays.")?;
    let pos = w.outer_position()?;
    let size = w.outer_size()?;
    let maximized = w.is_maximized()? || (crate::smoke() && previous.maximized);
    // Keep the last normal rectangle so unmaximizing after relaunch is useful.
    if maximized {
        let mut normal = screen.fit(previous, previous.monitor != screen.name);
        normal.maximized = true;
        return Ok(normal);
    }
    Ok(Placement {
        monitor: screen.name.clone(),
        x: pos.x,
        y: pos.y,
        width: size.width,
        height: size.height,
        maximized,
        reference: Some(screen.reference()),
    })
}

pub fn place(
    app: &AppHandle,
    label: &str,
    p: &Placement,
    screens: &[Display],
) -> Result<Placement> {
    let window = match app.get_webview_window(label) {
        Some(w) => w,
        None if label != "main" => WebviewWindowBuilder::new(app, label, WebviewUrl::default())
            .title("PyPythia · Research")
            .decorations(false)
            .visible(false)
            .focused(false)
            .build()?,
        None => return Err("Primary window is unavailable.".into()),
    };
    let screen = screens
        .iter()
        .find(|s| s.name == p.monitor)
        .ok_or("Display disconnected.")?;
    if window.is_minimized()? {
        window.unminimize()?;
    }
    if window.is_maximized()? {
        window.unmaximize()?;
    }
    // Move before sizing. Crossing a DPI boundary can resize the window.
    window.set_min_size(None::<PhysicalSize<u32>>)?;
    window.set_position(PhysicalPosition::new(p.x, p.y))?;
    // Tauri set_size accepts a client size. The saved bounds include the
    // invisible Windows resize frame, which varies with DPI.
    #[cfg(windows)]
    {
        use windows::Win32::UI::WindowsAndMessaging::{SetWindowPos, SWP_NOACTIVATE, SWP_NOZORDER};
        let hwnd = window.hwnd()?;
        // SAFETY: this handle belongs to the current, live Tauri window.
        unsafe {
            SetWindowPos(
                hwnd,
                None,
                p.x,
                p.y,
                p.width as i32,
                p.height as i32,
                SWP_NOACTIVATE | SWP_NOZORDER,
            )?;
        }
    }
    #[cfg(not(windows))]
    window.set_size(PhysicalSize::new(p.width, p.height))?;
    if screen.fits() {
        window.set_min_size(Some(tauri::LogicalSize::new(760., 560.)))?;
    }
    if !crate::smoke() {
        window.show()?;
    }
    if p.maximized {
        if crate::smoke() {
            return Ok(p.clone());
        }
        window.maximize()?;
    }
    read(&window, screens, p)
}
