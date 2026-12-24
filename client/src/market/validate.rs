//! Check wire shape, continuity and time visibility. The backend alone owns
//! permissions, calendar alignment, step selection and price calculations.
use super::*;
use wire::{
    bar_series::Coverage, market_bar::Status, market_gap::Reason, monthly_quality::Disposition,
};

fn require(ok: bool) -> Result<()> {
    if !ok {
        return Err(INVALID.into());
    }
    Ok(())
}

pub(super) fn id(s: &str) -> bool {
    !s.trim().is_empty() && s.len() <= 128
}

fn key(value: &Option<DatasetKey>) -> Result<&DatasetKey> {
    let key = value.as_ref().ok_or(INVALID)?;
    require(
        id(&key.version)
            && key.instrument.len() == 6
            && key.instrument.bytes().all(|c| c.is_ascii_uppercase()),
    )?;
    Ok(key)
}

type Bounds = (i64, i64);
type Position = (i64, u64);

fn bounds(range: Option<MarketRange>) -> Result<Bounds> {
    let range = range.ok_or(INVALID)?;
    let start = range.start_utc_us.ok_or(INVALID)?;
    let end = range.end_utc_us.ok_or(INVALID)?;
    require(start < end)?;
    Ok((start, end))
}

fn position(cursor: Option<MarketCursor>) -> Result<Position> {
    let cursor = cursor.ok_or(INVALID)?;
    Ok((
        cursor.available_utc_us.ok_or(INVALID)?,
        cursor.source_sequence.ok_or(INVALID)?,
    ))
}

pub(super) fn selection(
    dataset: &Option<DatasetKey>,
    range: &Option<MarketRange>,
    revision: &str,
) -> Result<()> {
    key(dataset)?;
    bounds(*range)?;
    require(id(revision))
}

pub(super) fn query(q: &BarQuery) -> Result<()> {
    selection(&q.key, &q.range, &q.policy_revision)?;
    position(q.cursor)?;
    require(
        (1..=6).contains(&q.timeframes.len())
            && q.timeframes.iter().enumerate().all(|(i, n)| {
                *n != 0 && MarketTimeframe::try_from(*n).is_ok() && !q.timeframes[..i].contains(n)
            }),
    )
}

fn limit(page: &Option<MarketPage>, has_rows: bool) -> Result<usize> {
    let page = page.as_ref().ok_or(INVALID)?;
    let request = page.request.as_ref().ok_or(INVALID)?;
    require(has_rows || (request.continuation.is_empty() && page.next.is_empty()))?;
    Ok(request.limit as usize)
}

fn catalog_key(entry: &DatasetEntry) -> Result<(&str, &str, i64)> {
    let dataset = key(&entry.key)?;
    require(entry.price_scale.is_some() && id(&entry.calendar_id) && id(&entry.availability_rule))?;
    Ok((
        &dataset.instrument,
        &dataset.version,
        bounds(entry.development)?.0,
    ))
}

pub(super) fn catalog(p: &DatasetPage, prior: &[DatasetPage]) -> Result<()> {
    require(p.entries.len() <= limit(&p.page, !p.entries.is_empty())?)?;
    let mut previous = prior.last().and_then(|x| x.entries.last());
    for entry in &p.entries {
        let current = catalog_key(entry)?;
        if let Some(old) = previous {
            require(catalog_key(old)? < current)?;
            if old.key == entry.key {
                require(
                    bounds(old.development)?.1 <= current.2
                        && old.price_scale == entry.price_scale
                        && old.calendar_id == entry.calendar_id
                        && old.availability_rule == entry.availability_rule,
                )?;
            }
        }
        previous = Some(entry);
    }
    Ok(())
}

pub(super) fn quality(
    q: &InspectQualityRequest,
    p: &QualityPage,
    prior: &[QualityPage],
) -> Result<()> {
    require(
        p.key == q.key
            && p.range == q.range
            && p.page.as_ref().ok_or(INVALID)?.policy_revision == q.policy_revision
            && p.months.len() <= limit(&p.page, !p.months.is_empty())?,
    )?;
    let (mut start, end) = bounds(q.range)?;
    if let Some(last) = prior.last().and_then(|x| x.months.last()) {
        start = bounds(last.range)?.1;
    }
    for month in &p.months {
        let (left, right) = bounds(month.range)?;
        require(left >= start && right <= end && month.disposition() != Disposition::Unspecified)?;
        start = right;
    }
    Ok(())
}

fn complete(value: Option<MarketOhlc>) -> bool {
    value.is_some_and(|v| {
        v.open.is_some() && v.high.is_some() && v.low.is_some() && v.close.is_some()
    })
}

fn bar(b: &MarketBar, (start, end): Bounds, cursor: Position) -> Result<Bounds> {
    let interval = bounds(b.interval)?;
    let available = position(b.available)?;
    require(
        interval.0 < end
            && interval.1 > start
            && interval.0 <= available.0
            && available <= cursor
            && b.quote_count > 0
            && complete(b.bid)
            && complete(b.ask)
            && complete(b.spread)
            && match b.status() {
                Status::Final => interval.1 <= available.0,
                Status::Developing => available.0 < interval.1,
                Status::Unspecified => false,
            },
    )?;
    Ok(interval)
}

fn gap(g: &MarketGap, (start, end): Bounds, cursor: Position) -> Result<Bounds> {
    let span = bounds(g.range)?;
    let known = position(g.known_at)?;
    require(
        g.reason() != Reason::Unspecified
            && span.0 >= start
            && span.1 <= end
            && span.1 <= known.0
            && known <= cursor,
    )?;
    Ok(span)
}

// A clock may run out of rows before its peers. Find its previous last
// row of each kind even if the preceding page has an empty series.
fn rows(
    s: &BarSeries,
    index: usize,
    prior: &[BarPage],
    range: Bounds,
    cursor: Position,
) -> Result<()> {
    let mut previous_bar = prior
        .iter()
        .rev()
        .find_map(|p| p.series.get(index)?.bars.last())
        .map(|b| bounds(b.interval))
        .transpose()?;
    let mut previous_gap = prior
        .iter()
        .rev()
        .find_map(|p| p.series.get(index)?.gaps.last())
        .map(|g| bounds(g.range))
        .transpose()?;
    let last_bar = previous_bar;
    let last_gap = previous_gap;
    for b in &s.bars {
        let span = bar(b, range, cursor)?;
        require(
            previous_bar.is_none_or(|r| r.1 <= span.0) && last_gap.is_none_or(|r| r.0 < span.0),
        )?;
        previous_bar = Some(span);
    }
    for g in &s.gaps {
        let span = gap(g, range, cursor)?;
        require(
            previous_gap.is_none_or(|r| r.1 <= span.0) && last_bar.is_none_or(|r| r.0 <= span.0),
        )?;
        previous_gap = Some(span);
    }
    Ok(())
}

pub(super) fn bars(q: &BarQuery, p: &BarPage, prior: &[BarPage]) -> Result<()> {
    let cursor = position(p.cursor)?;
    let original = position(q.cursor)?;
    let range = bounds(q.range)?;
    require(
        p.query.as_ref() == Some(q)
            && p.price_scale.is_some()
            && p.page.as_ref().ok_or(INVALID)?.policy_revision == q.policy_revision
            && p.series.len() == q.timeframes.len(),
    )?;
    if q.advance_one_quote {
        require(cursor > original && (range.0..range.1).contains(&cursor.0))?;
    } else {
        require(cursor == original)?;
    }
    if let Some(first) = prior.first() {
        require(
            p.price_scale == first.price_scale
                && p.cursor == first.cursor
                && p.series
                    .iter()
                    .map(|s| s.coverage)
                    .eq(first.series.iter().map(|s| s.coverage)),
        )?;
    }
    let any = p
        .series
        .iter()
        .any(|s| !s.bars.is_empty() || !s.gaps.is_empty());
    let max = limit(&p.page, any)?;
    for (index, s) in p.series.iter().enumerate() {
        require(
            s.timeframe == q.timeframes[index]
                && s.coverage() != Coverage::Unspecified
                && (s.coverage() != Coverage::Empty || s.bars.is_empty())
                && s.bars.len() + s.gaps.len() <= max,
        )?;
        rows(s, index, prior, range, cursor)?;
        // Coverage describes the whole query. A later page may have
        // no more bars for this clock while the other clocks continue.
        if p.page.as_ref().ok_or(INVALID)?.next.is_empty() {
            let mut observed = false;
            let mut missing = false;
            for page in prior.iter().chain(std::iter::once(p)) {
                let series = page.series.get(index).ok_or(INVALID)?;
                observed |= !series.bars.is_empty();
                missing |= series
                    .gaps
                    .iter()
                    .any(|g| g.reason() != Reason::SessionClosed);
            }
            let expected = match (observed, missing) {
                (false, _) => Coverage::Empty,
                (true, true) => Coverage::Partial,
                (true, false) => Coverage::Observed,
            };
            require(s.coverage() == expected)?;
        }
    }
    Ok(())
}
