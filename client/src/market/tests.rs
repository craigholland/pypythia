use super::*;
use serde::{de::DeserializeOwned, Serialize};
use serde_json::{json, Value};

fn cases() -> Value {
    serde_json::from_str(include_str!(
        "../../../contracts/fixtures/market-reads.json"
    ))
    .unwrap()
}

fn round_trip<T>(value: &Value) -> T
where
    T: Message + Default + DeserializeOwned + Serialize + PartialEq + std::fmt::Debug,
{
    let input: T = serde_json::from_value(value.clone()).unwrap();
    let wire = input.encode_to_vec();
    let decoded = T::decode(wire.as_slice()).unwrap();
    assert_eq!(decoded, input);
    let web = serde_json::to_value(&decoded).unwrap();
    assert_eq!(serde_json::from_value::<T>(web).unwrap(), input);
    decoded
}

fn pair(name: &str) -> (ReadBarsRequest, BarPage) {
    let case = &cases()["reads"][name];
    (round_trip(&case["request"]), round_trip(&case["response"]))
}

fn check(req: &ReadBarsRequest, pages: &[BarPage]) -> Result<()> {
    let q = req.query.as_ref().ok_or(INVALID)?;
    validate::query(q)?;
    let mut paging = Paging::start(req.page.clone())?;
    for (i, p) in pages.iter().enumerate() {
        let more = paging.accept(p.page.as_ref(), p.encoded_len())?;
        if more != (i + 1 < pages.len()) {
            return Err(INVALID.into());
        }
        validate::bars(q, p, &pages[..i])?;
    }
    Ok(())
}

#[test]
fn installed_fixture_crosses_wire_and_native_json() {
    let data = cases();
    let catalog: ListDatasetsRequest = round_trip(&data["catalog"]["request"]);
    let entries: DatasetPage = round_trip(&data["catalog"]["response"]);
    let mut paging = Paging::start(catalog.page).unwrap();
    assert!(!paging
        .accept(entries.page.as_ref(), entries.encoded_len())
        .unwrap());
    validate::catalog(&entries, &[]).unwrap();
    let inspect: InspectQualityRequest = round_trip(&data["quality"]["request"]);
    let mut report: QualityPage = round_trip(&data["quality"]["response"]);
    validate::quality(&inspect, &report, &[]).unwrap();
    assert_eq!(entries.entries[0].key, report.key);
    assert_eq!(
        serde_json::to_value(&report).unwrap()["months"][0]["rows"],
        "5"
    );
    report.key = None;
    assert!(validate::quality(&inspect, &report, &[]).is_err());

    for name in data["reads"].as_object().unwrap().keys() {
        let (request, response) = pair(name);
        if name.starts_with("page") {
            continue;
        }
        check(&request, &[response]).unwrap();
    }
    for e in data["errors"].as_object().unwrap().values() {
        let request: ReadBarsRequest = round_trip(&e["request"]);
        let (_, response) = pair("first");
        assert!(check(&request, &[response]).is_err());
    }
}

#[test]
fn pages_are_atomic_and_cannot_cross_snapshots() {
    let (request, first) = pair("page1");
    let (next, last) = pair("page2");
    assert_eq!(next.page, last.page.as_ref().unwrap().request);
    assert_eq!(next.query, request.query);
    check(&request, &[first.clone(), last.clone()]).unwrap();
    assert!(check(&request, std::slice::from_ref(&first)).is_err());
    assert!(check(&next, std::slice::from_ref(&last)).is_err());
    assert!(check(&request, &[first.clone(), first.clone()]).is_err());
    let changes: &[fn(&mut BarPage)] = &[
        |p| p.page.as_mut().unwrap().snapshot_id.push('x'),
        |p| p.page.as_mut().unwrap().policy_revision.push('x'),
        |p| {
            p.page
                .as_mut()
                .unwrap()
                .request
                .as_mut()
                .unwrap()
                .continuation
                .push(0)
        },
        |p| p.page.as_mut().unwrap().next = b"page-2".to_vec(),
        |p| p.price_scale = Some(0),
        |p| p.series[0].coverage = 1,
        |p| {
            p.series[0].gaps[0]
                .known_at
                .as_mut()
                .unwrap()
                .source_sequence = Some(u64::MAX)
        },
        |p| {
            p.query
                .as_mut()
                .unwrap()
                .key
                .as_mut()
                .unwrap()
                .version
                .push('x')
        },
        |p| p.cursor.as_mut().unwrap().source_sequence = Some(0),
    ];
    for change in changes {
        let mut broken = last.clone();
        change(&mut broken);
        assert!(check(&request, &[first.clone(), broken]).is_err());
    }
}

#[test]
fn reject_bad_bounds_order_missing_values_and_future_data() {
    let (request, data) = pair("six");
    assert_eq!(data.query.as_ref().unwrap().timeframes, [1, 2, 3, 4, 5, 6]);
    let changes: &[fn(&mut BarQuery)] = &[
        |q| q.range.as_mut().unwrap().start_utc_us = None,
        |q| q.range.as_mut().unwrap().end_utc_us = Some(0),
        |q| q.cursor.as_mut().unwrap().source_sequence = None,
        |q| q.timeframes[4] = 6,
        |q| q.timeframes[4] = 7,
        |q| q.key.as_mut().unwrap().instrument = "eurusd".into(),
    ];
    for change in changes {
        let mut q = request.query.clone().unwrap();
        change(&mut q);
        assert!(validate::query(&q).is_err());
    }
    let invalid: &[fn(&mut BarPage)] = &[
        |p| p.series.swap(2, 3),
        |p| {
            p.series[0].bars[0]
                .available
                .as_mut()
                .unwrap()
                .source_sequence = Some(u64::MAX)
        },
        |p| p.series[0].bars[0].status = 2,
        |p| p.series[1].bars[0].ask.as_mut().unwrap().open = None,
        |p| p.price_scale = None,
        |p| p.query.as_mut().unwrap().cursor = None,
    ];
    for change in invalid {
        let mut broken = data.clone();
        change(&mut broken);
        assert!(check(&request, &[broken]).is_err());
    }
}

#[test]
fn preserve_presence_and_integer_limits_across_the_webview() {
    let (request, mut step) = pair("step");
    let value = serde_json::to_value(&step).unwrap();
    assert_eq!(value["cursor"]["sourceSequence"], "9007199254740993");
    for bad in [
        json!(0),
        json!("01"),
        json!("+1"),
        json!("18446744073709551616"),
    ] {
        let mut changed = value.clone();
        changed["cursor"]["sourceSequence"] = bad;
        assert!(serde_json::from_value::<BarPage>(changed).is_err());
    }
    let mut first = step.clone();
    first.page.as_mut().unwrap().next = vec![1];
    step.page
        .as_mut()
        .unwrap()
        .request
        .as_mut()
        .unwrap()
        .continuation = vec![1];
    step.cursor.as_mut().unwrap().source_sequence = Some(9007199254740994);
    step.series[0].bars.clear();
    assert!(check(&request, &[first, step]).is_err());
    let cursor =
        json!({"availableUtcUs":i64::MIN.to_string(),"sourceSequence":u64::MAX.to_string()});
    assert_eq!(
        serde_json::to_value(round_trip::<MarketCursor>(&cursor)).unwrap(),
        cursor
    );
    let ohlc =
        json!({"open":"0","close":"-1","low":i64::MIN.to_string(),"high":i64::MAX.to_string()});
    assert_eq!(
        serde_json::to_value(round_trip::<MarketOhlc>(&ohlc)).unwrap(),
        ohlc
    );
}

#[test]
fn optional_service_failure_is_local_and_redacted() {
    assert!(supported(&["diagnostic".into()])
        .unwrap_err()
        .is::<Unsupported>());
    supported(&["market_snapshot_v1".into()]).unwrap();
    assert!(failure(Status::unimplemented("details")).is::<Unsupported>());
    assert!(failure(Status::unavailable("details")).is::<Unavailable>());
    assert!(failure(Status::not_found("details")).is::<Unavailable>());
    assert_eq!(
        failure(Status::permission_denied("private")).to_string(),
        "Market read refused."
    );
    assert_eq!(
        failure(Status::failed_precondition("token")).to_string(),
        STALE
    );
}

#[test]
fn paging_limits_apply_before_returning_any_data() {
    let (request, mut first) = pair("page1");
    let start = || Paging::start(request.page.clone()).unwrap();
    let mut paging = start();
    assert!(paging.accept(first.page.as_ref(), PAGE_BYTES + 1).is_err());
    let mut paging = start();
    paging.bytes = READ_BYTES;
    assert!(paging.accept(first.page.as_ref(), 1).is_err());
    first.page.as_mut().unwrap().next = vec![0; 257];
    assert!(start().accept(first.page.as_ref(), 1).is_err());
    for limit in [0, 257] {
        let mut page = request.page.clone();
        page.as_mut().unwrap().limit = limit;
        assert!(Paging::start(page).is_err());
    }
}

#[test]
fn timing_and_coverage_span_the_entire_read() {
    let (request, mut p) = pair("empty");
    let gap = &mut p.series[0].gaps[0];
    gap.known_at.as_mut().unwrap().available_utc_us = gap.range.unwrap().start_utc_us;
    assert!(check(&request, &[p]).is_err());
    let (request, mut p) = pair("delayed");
    p.series[0].bars[0].available = p.cursor;
    assert!(check(&request, std::slice::from_ref(&p)).is_err());
    p.series[0].bars.clear();
    assert!(check(&request, &[p]).is_err());
    let (request, mut first) = pair("six");
    let mut last = first.clone();
    first.page.as_mut().unwrap().next = vec![1];
    last.page
        .as_mut()
        .unwrap()
        .request
        .as_mut()
        .unwrap()
        .continuation = vec![1];
    first.series[0].bars.clear();
    for series in &mut last.series[1..] {
        series.bars.clear();
    }
    check(&request, &[first, last]).unwrap();
}

#[test]
fn immutable_catalog_rules_apply_across_pages() {
    let first: DatasetPage = round_trip(&cases()["catalog"]["response"]);
    let mut last = first.clone();
    let span = last.entries[0].development.as_mut().unwrap();
    span.start_utc_us = span.end_utc_us;
    span.end_utc_us = Some(span.start_utc_us.unwrap() + 1);
    validate::catalog(&last, std::slice::from_ref(&first)).unwrap();
    last.entries[0].price_scale = Some(0);
    assert!(validate::catalog(&last, &[first]).is_err());
}
