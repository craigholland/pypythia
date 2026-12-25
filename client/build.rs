fn main() {
    for input in [
        "../tools/contracts.py",
        "../tools/contract-release.json",
        "../pyproject.toml",
        "../uv.lock",
        "../.venv/Lib/site-packages/pythia_api",
        "../.venv/Lib/site-packages/pypythia_grpc-1.1.0.dist-info/METADATA",
        "../contracts",
    ] {
        println!("cargo:rerun-if-changed={input}");
    }
    let status = std::process::Command::new("../.venv/Scripts/python.exe")
        .args(["-I", "-B", "../tools/contracts.py"])
        .status()
        .expect("prepare the contract package with tools/check.ps1 first");
    assert!(status.success(), "contract verification failed");

    let spec = "../contracts/proto/pythia_api/v1/platform.proto";
    std::env::set_var("PROTOC", protoc_bin_vendored::protoc_bin_path().unwrap());
    let mut client = tonic_prost_build::configure()
        .build_server(false)
        .type_attribute(".", "#[derive(serde::Serialize,serde::Deserialize)]")
        .message_attribute(".pythia.v1.Submission", "#[serde(deny_unknown_fields)]");
    // Preserve integer precision before a health snapshot or page reaches JS.
    for field in [
        "ResourceSample.observed_at_unix_ms",
        "RuntimeCursor.sequence",
        "RuntimeEvent.sequence",
        "RuntimeEvent.occurred_at_unix_ms",
    ] {
        client = client.field_attribute(
            format!(".pythia.v1.{field}"),
            r#"#[serde(with = "crate::decimal")]"#,
        );
    }
    for field in ["memory_used_bytes", "memory_limit_bytes"] {
        client = client.field_attribute(
            format!(".pythia.v1.ResourceSample.{field}"),
            r#"#[serde(default, with = "crate::decimal::optional")]"#,
        );
    }
    let market = "../contracts/proto/pythia_api/v1/market.proto";
    market_json(client)
        .compile_protos(&[spec, market], &["../contracts/proto"])
        .expect("generate v1 client");
}

// Match the released fixture spelling at the WebView boundary, without
// changing the older snake_case platform API. Protobuf stays fully native.
fn market_json(mut b: tonic_prost_build::Builder) -> tonic_prost_build::Builder {
    for message in [
        "MarketPageRequest",
        "MarketPage",
        "DatasetKey",
        "MarketRange",
        "MarketCursor",
        "ListDatasetsRequest",
        "DatasetEntry",
        "DatasetPage",
        "InspectQualityRequest",
        "MonthlyQuality",
        "QualityPage",
        "BarQuery",
        "ReadBarsRequest",
        "MarketOhlc",
        "MarketBar",
        "MarketGap",
        "BarSeries",
        "BarPage",
    ] {
        b = b.message_attribute(
            format!(".pythia.v1.{message}"),
            r#"#[serde(default, rename_all = "camelCase", deny_unknown_fields)]"#,
        );
    }
    for (codec, fields) in [
        (
            "decimal::optional",
            concat!(
                "MarketRange.start_utc_us MarketRange.end_utc_us ",
                "MarketCursor.available_utc_us MarketCursor.source_sequence ",
                "MarketOhlc.open MarketOhlc.high ",
                "MarketOhlc.low MarketOhlc.close ",
            ),
        ),
        (
            "decimal",
            concat!(
                "MarketBar.quote_count MonthlyQuality.rows ",
                "MonthlyQuality.repeated_timestamps MonthlyQuality.identical_duplicates ",
                "MonthlyQuality.timestamp_reversals MonthlyQuality.unexplained_gaps ",
                "MonthlyQuality.outside_session MonthlyQuality.tied_groups ",
                "MonthlyQuality.differing_price_groups MonthlyQuality.scheduled_closures ",
            ),
        ),
        (
            "market::json::token",
            "MarketPageRequest.continuation MarketPage.next",
        ),
        ("market::json::clocks", "BarQuery.timeframes"),
        ("market::json::clock", "BarSeries.timeframe"),
        ("market::json::coverage", "BarSeries.coverage"),
        ("market::json::status", "MarketBar.status"),
        ("market::json::reason", "MarketGap.reason"),
        ("market::json::disposition", "MonthlyQuality.disposition"),
    ] {
        for field in fields.split_whitespace() {
            b = b.field_attribute(
                format!(".pythia.v1.{field}"),
                format!(r#"#[serde(with = "crate::{codec}")]"#),
            );
        }
    }
    b
}
