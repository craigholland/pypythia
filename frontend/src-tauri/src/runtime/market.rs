//! One-shot reads on the observed launch, independent of diagnostic mutations.
use super::Runtime;
use pythia_client::market::{
    BarPage, DatasetPage, InspectQualityRequest, ListDatasetsRequest, QualityPage, ReadBarsRequest,
    Reader, Refused, Unavailable, Unsupported,
};
use serde::{Deserialize, Serialize};
use std::{
    future::{poll_fn, Future},
    pin::pin,
    task::Poll,
};
use tauri::async_runtime::{channel, Receiver, Sender};
use tauri::{State, WebviewWindow};

#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub struct Ticket {
    view: u32,
    order: u32,
}

// One bounded slot per subscribed window. Keep the high-water mark after
// cancellation so even a delayed IPC invocation cannot supersede a newer seek.
#[derive(Default)]
pub(super) struct WindowRead {
    order: u32,
    active: Option<Sender<()>>,
}

impl WindowRead {
    fn begin(&mut self, order: u32) -> Result<Receiver<()>, Failure> {
        if order <= self.order {
            return Err(Failure::Failed);
        }
        let (tx, rx) = channel(1);
        self.order = order;
        self.active = Some(tx);
        Ok(rx)
    }
    fn cancel(&mut self, order: u32) {
        if order >= self.order {
            self.order = order;
            self.active = None;
        }
    }
}

// Dropping the in-flight tonic future interrupts the RPC, including paging.
async fn until_cancelled<T>(
    mut cancelled: Receiver<()>,
    read: impl Future<Output = T>,
) -> Result<T, Failure> {
    let mut work = pin!(read);
    poll_fn(|cx| {
        if cancelled.poll_recv(cx).is_ready() {
            Poll::Ready(Err(Failure::Failed))
        } else {
            work.as_mut().poll(cx).map(Ok)
        }
    })
    .await
}

#[derive(Deserialize)]
#[serde(
    tag = "kind",
    content = "request",
    rename_all = "lowercase",
    deny_unknown_fields
)]
pub enum Selection {
    Catalog(ListDatasetsRequest),
    Quality(InspectQualityRequest),
    Bars(ReadBarsRequest),
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum Pages {
    Catalog(Vec<DatasetPage>),
    Quality(Vec<QualityPage>),
    Bars(Vec<BarPage>),
}

#[derive(Debug, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Failure {
    Unavailable,
    Refused,
    Failed,
}

fn sanitize(error: Box<dyn std::error::Error + Send + Sync>) -> Failure {
    if error.is::<Refused>() {
        Failure::Refused
    } else if error.is::<Unsupported>() || error.is::<Unavailable>() {
        Failure::Unavailable
    } else {
        Failure::Failed
    }
}

impl Runtime {
    #[cfg(debug_assertions)]
    pub fn smoke_ticket(&self, label: &str) -> Option<Ticket> {
        let state = self.connection.lock().unwrap();
        Some(Ticket {
            view: state.views.get(label)?.id(),
            order: state.reads.get(label)?.order.checked_add(1)?,
        })
    }

    fn with_read<T>(
        &self,
        label: &str,
        ticket: Ticket,
        f: impl FnOnce(&mut WindowRead) -> T,
    ) -> Result<T, Failure> {
        let mut state = self.connection.lock().unwrap();
        if state.views.get(label).map(|v| v.id()) != Some(ticket.view) {
            return Err(Failure::Unavailable);
        }
        Ok(f(state.reads.entry(label.to_owned()).or_default()))
    }
    fn attached(&self, label: &str, launch: &str) -> Result<u32, Failure> {
        let state = self.connection.lock().unwrap();
        let live = state.latest.as_ref().ok_or(Failure::Unavailable)?;
        if live["state"] != "running"
            || live["launch"] != launch
            || !live["features"]
                .as_array()
                .is_some_and(|items| items.iter().any(|v| v == "market_snapshot_v1"))
        {
            return Err(Failure::Unavailable);
        }
        Ok(state.views.get(label).ok_or(Failure::Unavailable)?.id())
    }

    pub async fn market(
        &self,
        label: &str,
        launch: &str,
        selection: Selection,
        ticket: Option<Ticket>,
    ) -> Result<Pages, Failure> {
        let view = self.attached(label, launch)?;
        let reader = Reader::observed(launch);
        let result = match selection {
            Selection::Catalog(q) => reader.list_datasets(q).await.map(Pages::Catalog),
            Selection::Quality(q) => reader.inspect_quality(q).await.map(Pages::Quality),
            Selection::Bars(q) => {
                let t = ticket.ok_or(Failure::Failed)?;
                let rx = self.with_read(label, t, |slot| slot.begin(t.order))??;
                let pages = until_cancelled(rx, reader.read_bars(q)).await?;
                self.with_read(label, t, |slot| {
                    if slot.order != t.order || slot.active.take().is_none() {
                        Err(Failure::Failed)
                    } else {
                        Ok(())
                    }
                })??;
                pages.map(Pages::Bars)
            }
        };
        if self.attached(label, launch)? != view {
            return Err(Failure::Unavailable);
        }
        result.map_err(sanitize)
    }
}

#[tauri::command]
pub async fn market_read(
    window: WebviewWindow,
    runtime: State<'_, Runtime>,
    launch: String,
    selection: Selection,
    ticket: Option<Ticket>,
) -> Result<Pages, Failure> {
    #[cfg(debug_assertions)]
    let start = std::time::Instant::now();
    let result = runtime
        .market(window.label(), &launch, selection, ticket)
        .await;
    #[cfg(debug_assertions)]
    if ticket.is_some() && crate::smoke::replay_trial() {
        println!(
            "BARS {}",
            serde_json::json!({"label":window.label(),"ms":start.elapsed().as_secs_f64()*1000.0})
        );
    }
    result
}

#[tauri::command]
pub fn cancel_bars(
    window: WebviewWindow,
    runtime: State<'_, Runtime>,
    ticket: Ticket,
) -> Result<(), Failure> {
    runtime.with_read(window.label(), ticket, |slot| slot.cancel(ticket.order))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reordered_commands_cancel_only_their_own_read() {
        let mut first = WindowRead::default();
        let mut other = WindowRead::default();
        let old = first.begin(1).unwrap();
        let second = other.begin(1).unwrap();
        let new = first.begin(2).unwrap();
        first.cancel(1);
        assert!(old.is_closed() && !new.is_closed() && !second.is_closed());
        first.cancel(3);
        assert!(first.begin(3).is_err());
        assert!(first.begin(2).is_err());
        assert!(new.is_closed() && !second.is_closed());
        assert_eq!(
            tauri::async_runtime::block_on(until_cancelled(new, std::future::pending::<()>())),
            Err(Failure::Failed)
        );
    }

    #[test]
    fn no_transport_detail_reaches_the_webview() {
        assert_eq!(sanitize(Box::new(Refused)), Failure::Refused);
        assert_eq!(sanitize(Box::new(Unsupported)), Failure::Unavailable);
        assert_eq!(sanitize(Box::new(Unavailable)), Failure::Unavailable);
        assert_eq!(sanitize("private transport detail".into()), Failure::Failed);
    }
}
