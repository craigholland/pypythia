//! One-shot reads on the observed launch, independent of diagnostic mutations.
use super::Runtime;
use pythia_client::market::{
    BarPage, DatasetPage, InspectQualityRequest, ListDatasetsRequest, QualityPage, ReadBarsRequest,
    Reader, Refused, Unavailable, Unsupported,
};
use serde::{Deserialize, Serialize};
use tauri::{State, WebviewWindow};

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
    ) -> Result<Pages, Failure> {
        let view = self.attached(label, launch)?;
        let reader = Reader::observed(launch);
        let result = match selection {
            Selection::Catalog(q) => reader.list_datasets(q).await.map(Pages::Catalog),
            Selection::Quality(q) => reader.inspect_quality(q).await.map(Pages::Quality),
            Selection::Bars(q) => reader.read_bars(q).await.map(Pages::Bars),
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
) -> Result<Pages, Failure> {
    runtime.market(window.label(), &launch, selection).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_transport_detail_reaches_the_webview() {
        assert_eq!(sanitize(Box::new(Refused)), Failure::Refused);
        assert_eq!(sanitize(Box::new(Unsupported)), Failure::Unavailable);
        assert_eq!(sanitize(Box::new(Unavailable)), Failure::Unavailable);
        assert_eq!(sanitize("private transport detail".into()), Failure::Failed);
    }
}
