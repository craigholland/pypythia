mod market;
use pythia_client::{events, Result};
use serde_json::Value;

async fn page(args: &[String]) -> Result<Value> {
    let usage = "Expected events [LIMIT [GENERATION SEQUENCE]]";
    let limit = args
        .first()
        .map_or(Ok(64), |s| s.parse::<u32>().map_err(|_| usage))?;
    let after = match args {
        [] | [_] => None,
        [_, generation, raw] => {
            let sequence = raw.parse::<u64>().map_err(|_| usage)?;
            if sequence.to_string() != *raw {
                return Err(usage.into());
            }
            Some(events::RuntimeCursor {
                generation: generation.clone(),
                sequence,
            })
        }
        _ => return Err(usage.into()),
    };
    Ok(serde_json::to_value(events::read(limit, after).await?)?)
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let action = args.first().map(String::as_str).unwrap_or("status");
    let label = args.get(1).map(String::as_str).unwrap_or("");
    let executor = args.get(2).map(String::as_str).unwrap_or("cpu");
    let valid = match action {
        "open" => false,
        "events" | "market" => true,
        "receipt" => args.len() == 2,
        "diagnose" => args.len() <= 3,
        _ => args.len() <= 1,
    };
    if !valid {
        eprintln!("Unexpected arguments");
        std::process::exit(2);
    }
    let result = match action {
        "events" => page(&args[1..]).await,
        "market" => market::read(&args[1..]).await,
        _ => pythia_client::execute(action, label, executor).await,
    };
    match result {
        Ok(data) => println!("{data}"),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
