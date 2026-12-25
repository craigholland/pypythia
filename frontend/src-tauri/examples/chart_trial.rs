//! Opt-in WebView2 host for tools.chart_trial.run. No desktop state or runtime commands.
use std::{
    env,
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
};
use tauri::{Manager, Url, WebviewUrl, WebviewWindowBuilder};

fn main() {
    let count = match env::args().nth(1).as_deref() {
        Some("hidden") => 0,
        Some("single") => 1,
        Some("dual") => 2,
        _ => panic!("Use the chart trial runner"),
    };
    let root = env::current_dir().unwrap();
    let profile = root.join("webview");
    assert_eq!(
        env::var_os("WEBVIEW2_USER_DATA_FOLDER"),
        Some(profile.clone().into())
    );
    assert!(!profile.exists());
    let url = Url::from_file_path(root.join("trial.html")).unwrap();
    let mut context = tauri::generate_context!();
    context.config_mut().app.windows.clear();
    tauri::Builder::default()
        .setup(move |app| {
            let mut monitors = app.available_monitors()?;
            monitors.retain(|m| m.size().width >= 1280 && m.size().height >= 720);
            monitors.sort_by_key(|m| std::cmp::Reverse(m.size().width * m.size().height));
            let expected = count.max(1);
            assert!(monitors.len() >= expected);
            let ready = Arc::new(AtomicUsize::new(0));
            let done = Arc::new(AtomicUsize::new(0));
            for (i, monitor) in monitors.iter().take(expected).enumerate() {
                let ready = ready.clone();
                let done = done.clone();
                let page = url.clone();
                let view = WebviewWindowBuilder::new(
                    app,
                    format!("trial-{i}"),
                    WebviewUrl::External(url.clone()),
                )
                .data_directory(profile.clone())
                .visible(false)
                .focusable(false)
                .focused(false)
                .inner_size(1280., 800.)
                .on_navigation(move |target| target == &page)
                .on_document_title_changed(move |window, title| {
                    let owner = window.app_handle();
                    if title == "armed" && ready.fetch_add(1, Ordering::SeqCst) + 1 == expected {
                        println!("START");
                        for view in owner.webview_windows().values() {
                            view.eval("runTrial()").unwrap();
                        }
                    } else if let Some(result) = title.strip_prefix("result ") {
                        println!("VIEW {result}");
                        if done.fetch_add(1, Ordering::SeqCst) + 1 == expected {
                            // Keep the process tree alive until the runner takes its end sample.
                            let app = owner.clone();
                            std::thread::spawn(move || {
                                let _ = std::io::stdin().read_line(&mut String::new());
                                app.exit(0);
                            });
                        }
                    } else if title.starts_with("failed ") {
                        eprintln!("{title}");
                        owner.exit(1);
                    }
                })
                .build()?;
                if count > 0 {
                    let origin = monitor.position();
                    view.set_position(tauri::PhysicalPosition::new(origin.x + 24, origin.y + 24))?;
                    view.maximize()?;
                    view.show()?;
                    if !view.is_maximized()?
                        || view.current_monitor()?.map(|m| *m.position()) != Some(*origin)
                    {
                        return Err("Trial window placement failed".into());
                    }
                }
            }
            Ok(())
        })
        .run(context)
        .expect("chart trial");
}
