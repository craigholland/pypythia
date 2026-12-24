//! Read-only MarketData client. Only complete reads leave this module.
//! A dropped future cancels the in-flight RPC and discards every buffered page.
pub(crate) mod json;
#[cfg(test)]
mod tests;
mod validate;

use super::{conflict, connect, for_launch, observe, runtime_root, state, valid_id, wire, Result};
use prost::Message;
use std::{collections::HashSet, env};
use tonic::{transport::Channel, Code, Request, Response, Status};
use wire::market_data_client::MarketDataClient;

pub use wire::{
    BarPage, BarQuery, BarSeries, DatasetEntry, DatasetKey, DatasetPage, InspectQualityRequest,
    ListDatasetsRequest, MarketBar, MarketCursor, MarketGap, MarketOhlc, MarketPage,
    MarketPageRequest, MarketRange, MarketTimeframe, MonthlyQuality, QualityPage, ReadBarsRequest,
};

const INVALID: &str = "Invalid market read. Discard all pages.";
const STALE: &str = "Market snapshot expired. Start a new read with the explicit version.";
const UNAVAILABLE: &str = "Markets unavailable on this backend.";
const PAGE_BYTES: usize = 1024 * 1024;
const READ_BYTES: usize = 16 * PAGE_BYTES;
const MAX_PAGES: usize = 256;

/// The observed launch lacks the capability or its advertised service.
#[derive(Debug)]
pub struct Unsupported;

impl std::fmt::Display for Unsupported {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(UNAVAILABLE)
    }
}

impl std::error::Error for Unsupported {}

fn supported(features: &[String]) -> Result<()> {
    if !features.iter().any(|s| s == "market_snapshot_v1") {
        return Err(Unsupported.into());
    }
    Ok(())
}

// Never carry server details, trailers, suggested versions or partial results
// into the desktop. No errors here change the platform's health status.
fn failure(status: Status) -> Box<dyn std::error::Error + Send + Sync> {
    match status.code() {
        Code::Unimplemented => return Box::new(Unsupported),
        Code::InvalidArgument => INVALID,
        Code::FailedPrecondition => STALE,
        Code::PermissionDenied | Code::Unauthenticated => "Market read refused.",
        Code::NotFound => "Requested market data unavailable.",
        Code::ResourceExhausted => "Market read too large.",
        Code::Cancelled | Code::DeadlineExceeded => "Market read interrupted.",
        _ => "Market read failed.",
    }
    .into()
}

struct Paging {
    request: MarketPageRequest,
    binding: Option<(String, String)>,
    issued: HashSet<Vec<u8>>,
    bytes: usize,
}

impl Paging {
    fn start(request: Option<MarketPageRequest>) -> Result<Self> {
        let request = request.ok_or(INVALID)?;
        if !validate::id(&request.request_id)
            || !(1..=256).contains(&request.limit)
            || !request.continuation.is_empty()
        {
            return Err(INVALID.into());
        }
        Ok(Self {
            request,
            binding: None,
            issued: HashSet::new(),
            bytes: 0,
        })
    }

    // The caller cannot import a token from another query, method or launch.
    fn accept(&mut self, page: Option<&MarketPage>, size: usize) -> Result<bool> {
        let page = page.ok_or(INVALID)?;
        if page.request.as_ref() != Some(&self.request)
            || !validate::id(&page.snapshot_id)
            || !validate::id(&page.policy_revision)
            || page.next.len() > 256
        {
            return Err(INVALID.into());
        }
        let key = (page.snapshot_id.clone(), page.policy_revision.clone());
        if self.binding.get_or_insert_with(|| key.clone()) != &key {
            return Err(STALE.into());
        }
        self.bytes += size;
        if size > PAGE_BYTES || self.bytes > READ_BYTES {
            return Err("Market read too large.".into());
        }
        if page.next.is_empty() {
            return Ok(false);
        }
        if self.issued.len() + 1 >= MAX_PAGES {
            return Err("Market read too large.".into());
        }
        if !self.issued.insert(page.next.clone()) {
            return Err(INVALID.into());
        }
        self.request.continuation.clone_from(&page.next);
        Ok(true)
    }
}

// One channel and one immutable selection per logical read. Only the opaque
// continuation changes. No retry or auto-selection on an expired snapshot.
async fn collect<Q, R: Message>(
    first: Option<MarketPageRequest>,
    build: impl Fn(MarketPageRequest) -> Q,
    mut send: impl AsyncFnMut(
        &mut MarketDataClient<Channel>,
        Request<Q>,
    ) -> std::result::Result<Response<R>, Status>,
    header: fn(&R) -> Option<&MarketPage>,
    validate: impl Fn(&R, &[R]) -> Result<()>,
) -> Result<Vec<R>> {
    let mut paging = Paging::start(first)?;
    let dir = runtime_root()?;
    let current = state(&dir)?;
    let launch = current["launch"]
        .as_str()
        .filter(|id| valid_id(id))
        .ok_or(UNAVAILABLE)?;
    if current["state"] != "running" {
        return Err(UNAVAILABLE.into());
    }
    let channel = connect(&dir).await?;
    let (_, health) = observe(&dir, channel.clone()).await?;
    let configured = env::var("ENABLE_PYTHIA_CORE").unwrap_or_else(|_| "false".into());
    if let Some(reason) = conflict(&health, &configured, launch) {
        return Err(reason.into());
    }
    supported(&health.features)?;
    let mut client = MarketDataClient::new(channel).max_decoding_message_size(PAGE_BYTES);
    let mut pages = Vec::new();
    loop {
        let request = for_launch(&dir, build(paging.request.clone()), launch)?;
        let reply = send(&mut client, request)
            .await
            .map_err(failure)?
            .into_inner();
        let now = state(&dir)?;
        if now["state"] != "running" || now["launch"] != launch {
            return Err(STALE.into());
        }
        let more = paging.accept(header(&reply), reply.encoded_len())?;
        validate(&reply, &pages)?;
        pages.push(reply);
        if !more {
            return Ok(pages);
        }
    }
}

/// List authorized version ranges without choosing a default dataset.
pub async fn list_datasets(request: ListDatasetsRequest) -> Result<Vec<DatasetPage>> {
    collect(
        request.page,
        |page| ListDatasetsRequest { page: Some(page) },
        async |c, r| c.list_datasets(r).await,
        |p| p.page.as_ref(),
        validate::catalog,
    )
    .await
}

/// Fetch a separate, price-free inspection. Never merge it into replay.
pub async fn inspect_quality(request: InspectQualityRequest) -> Result<Vec<QualityPage>> {
    validate::selection(&request.key, &request.range, &request.policy_revision)?;
    collect(
        request.page.clone(),
        |page| InspectQualityRequest {
            page: Some(page),
            ..request.clone()
        },
        async |c, r| c.inspect_quality(r).await,
        |p| p.page.as_ref(),
        |p, prior| validate::quality(&request, p, prior),
    )
    .await
}

/// Read one ordered set of clocks. A retry uses the identical initial request.
pub async fn read_bars(request: ReadBarsRequest) -> Result<Vec<BarPage>> {
    let query = request.query.ok_or(INVALID)?;
    validate::query(&query)?;
    collect(
        request.page,
        |page| ReadBarsRequest {
            page: Some(page),
            query: Some(query.clone()),
        },
        async |c, r| c.read_bars(r).await,
        |p| p.page.as_ref(),
        |p, prior| validate::bars(&query, p, prior),
    )
    .await
}
