//! Synthetic TLS probe for tests/test_live_market.py. No application commands.
use pythia_client::{market, Result};
use serde_json::{json, Value};

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    if let Err(error) = exercise().await {
        eprintln!("{error}");
        std::process::exit(1);
    }
    Ok(())
}

async fn exercise() -> Result<()> {
    if std::env::var("PYPYTHIA_LIVE").as_deref() != Ok("1") {
        return Err("Run through the live acceptance test.".into());
    }
    let data: Value =
        serde_json::from_str(include_str!("../../contracts/fixtures/market-reads.json"))?;
    let catalog =
        market::list_datasets(serde_json::from_value(data["catalog"]["request"].clone())?).await?;
    let report =
        market::inspect_quality(serde_json::from_value(data["quality"]["request"].clone())?)
            .await?;
    let mut output = json!({"catalog": catalog, "quality": report});
    for name in ["six", "step", "step", "page1"] {
        let request = serde_json::from_value(data["reads"][name]["request"].clone())?;
        let pages = serde_json::to_value(market::read_bars(request).await?)?;
        if name == "step" && !output[name].is_null() {
            assert_eq!(output[name], pages);
        }
        output[name] = pages;
    }
    println!("{output}");
    Ok(())
}
