//! Debug-only WebViews. Only the explicit two-display trial may show them.
//! Only fixed UI actions are accepted. No paths, script or runtime commands.
use crate::{
    desktop::{Action, Desktop},
    Runtime,
};
use serde_json::json;
use std::{
    io::BufRead,
    sync::{Condvar, Mutex},
    time::Duration,
};
use tauri::{AppHandle, Manager};

// Hold one selected write until a primary shutdown reaches the other window.
static HELD: Mutex<bool> = Mutex::new(false);
static RELEASE: Condvar = Condvar::new();
pub fn before_navigation() {
    let held = HELD.lock().unwrap();
    if *held {
        println!("PENDING");
        let (_guard, timeout) = RELEASE
            .wait_timeout_while(held, Duration::from_secs(10), |held| *held)
            .unwrap();
        if timeout.timed_out() {
            println!("SMOKE_ERROR pending write timed out");
        }
    }
}
pub fn preparing() {
    let mut held = HELD.lock().unwrap();
    if *held {
        println!("DRAINING");
        *held = false;
        RELEASE.notify_all();
    }
}

pub fn enabled() -> bool {
    std::env::var("PYPYTHIA_SMOKE").as_deref() == Ok("windows")
}
pub fn replay_trial() -> bool {
    enabled()
        && matches!(
            std::env::var("PYPYTHIA_REPLAY_TRIAL").as_deref(),
            Ok("visible" | "preflight")
        )
}
pub fn start(app: AppHandle) {
    std::thread::spawn(move || {
        for line in std::io::stdin()
            .lock()
            .lines()
            .map_while(std::result::Result::ok)
        {
            if let Err(e) = command(&app, &line) {
                println!("SMOKE_ERROR {e}");
            }
        }
    });
}

fn command(app: &AppHandle, cmd: &str) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let desktop = app.state::<Desktop>();
    let main = app.get_webview_window("main").ok_or("No primary")?;
    let secondary = || {
        app.webview_windows()
            .into_values()
            .find(|w| w.label() != "main")
            .ok_or("No secondary")
    };
    match cmd {
        "trial-open" | "trial-seek" | "trial-warm" | "trial-run" if replay_trial() => {
            let visible = std::env::var("PYPYTHIA_REPLAY_TRIAL").as_deref() == Ok("visible");
            let windows = [main, secondary()?];
            if visible && cmd == "trial-open" {
                for w in &windows {
                    w.set_focusable(false)?;
                    w.maximize()?;
                    w.show()?;
                    if !w.is_maximized()? {
                        return Err("Trial window is not maximized".into());
                    }
                }
            }
            for w in windows {
                w.eval(format!(
                    "({})('{}',{})",
                    include_str!("replay-trial.js"),
                    cmd,
                    visible
                ))?;
            }
        }
        "inspect" => {
            let layout = desktop.inspect(app, Action::Inspect)?;
            let mut frames = Vec::new();
            for w in app.webview_windows().into_values() {
                let pos = w.outer_position()?;
                let size = w.outer_size()?;
                frames.push(json!({
                    "id":w.label(),"x":pos.x,"y":pos.y,"width":size.width,"height":size.height,
                    "scale":w.scale_factor()?,"visible":w.is_visible()?
                }));
            }
            let subscriptions = app.state::<Runtime>().subscriber_count();
            println!(
                "DESKTOP {}",
                json!({"layout":layout,"frames":frames,"subscriptions":subscriptions})
            );
        }
        "close" => main.close()?,
        "secondary-close" => secondary()?.close()?,
        "remount" => main.reload()?,
        "bell" => main.eval("document.querySelector('button.bell')?.click()")?,
        "mark" => main.eval("document.querySelector('.inbox .mark-shown')?.click()")?,
        "markets" => main.eval("document.querySelectorAll('nav button')[1].click()")?,
        "chart-one" | "chart-six" | "chart-other" | "chart-deny" | "chart-refuse"
        | "chart-check" | "chart-ties" | "chart-resume" | "chart-prefix" => {
            let window = if matches!(cmd, "chart-other" | "chart-check") {
                secondary()?
            } else {
                main
            };
            let launch = app.state::<Runtime>().smoke_launch().ok_or("No launch")?;
            window.eval(format!(
                "({})('{}',{},{})",
                include_str!("market-smoke.js"),
                cmd,
                json!(launch),
                json!(app.state::<Runtime>().smoke_ticket(window.label()))
            ))?;
        }
        "designer" => secondary()?.eval("document.querySelectorAll('nav button')[4].click()")?,
        "results" => secondary()?.eval("document.querySelectorAll('nav button')[6].click()")?,
        "pending" => {
            *HELD.lock().unwrap() = true;
            secondary()?
                .eval("for(const i of [1,6])document.querySelectorAll('nav button')[i].click()")?;
        }
        "displays" => main.eval("document.querySelector('.global button').click()")?,
        "cancel" | "cancel-overview" | "discard" | "save" | "restore" | "save-layout" => {
            let (panel, index) = match cmd {
                "restore" => ("Displays", 2),
                "save-layout" => ("Displays", 1),
                "discard" => ("Save layout changes?", 2),
                "save" => ("Save layout changes?", 1),
                _ => ("Save layout changes?", 3),
            };
            // A following navigation proves Cancel actually re-enabled edits.
            let after = if cmd == "cancel-overview" {
                "document.querySelectorAll('nav button')[0].click();"
            } else {
                ""
            };
            main.eval(format!(r#"(()=>{{
              let tries=0;
              function choose(){{
                const btn=document.querySelector('dialog[aria-label="{panel}"] .layout-controls button:nth-child({index})');
                if(btn&&!btn.matches(':disabled')) {{btn.click();{after}}}
                else if(++tries<40)setTimeout(choose,50);
              }}
              choose();
            }})()"#))?;
        }
        "dismiss" => main.eval(
            "document.querySelector('dialog[aria-label=Displays] .panel-heading button')?.click()",
        )?,
        "add" | "move" | "recover" => {
            let projection = desktop.inspect(app, Action::Inspect)?;
            let target = projection
                .displays
                .iter()
                .find(|s| s.usable && !s.primary)
                .or_else(|| projection.displays.iter().find(|s| s.usable))
                .ok_or("No display")?
                .name
                .clone();
            let action = match cmd {
                "add" => Action::Add { display: target },
                "recover" => Action::Move {
                    window: projection.absent().ok_or("No missing window")?,
                    display: target,
                },
                _ => Action::Move {
                    window: "main".into(),
                    display: target,
                },
            };
            desktop.inspect(app, action)?;
            crate::desktop::changed(app);
        }
        _ => return Err("Unknown probe".into()),
    }
    Ok(())
}
