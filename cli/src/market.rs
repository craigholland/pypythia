//! Read-only market inspection. The shared client owns paging and authentication.
use pythia_client::{market::*, Result};
use serde_json::{to_value, Value};
use std::str::FromStr;

const USAGE: &str = "Expected market catalog | market quality PAIR VERSION POLICY START_US END_US | market bars PAIR VERSION POLICY START_US END_US CURSOR_US SEQUENCE [1W,1D,4H,1H,15m,5m]";

fn exact<T: FromStr + ToString>(raw: &str) -> Result<T> {
    let value = raw.parse::<T>().map_err(|_| USAGE)?;
    if value.to_string() != raw {
        return Err(USAGE.into());
    }
    Ok(value)
}

fn clocks(names: &str) -> Result<Vec<i32>> {
    let mut out = Vec::new();
    for name in names.split(',') {
        let clock = match name {
            "1W" => MarketTimeframe::Week1,
            "1D" => MarketTimeframe::Day1,
            "4H" => MarketTimeframe::Hour4,
            "1H" => MarketTimeframe::Hour1,
            "15m" => MarketTimeframe::Minute15,
            "5m" => MarketTimeframe::Minute5,
            _ => return Err(USAGE.into()),
        } as i32;
        if out.contains(&clock) {
            return Err(USAGE.into());
        }
        out.push(clock);
    }
    Ok(out)
}

pub async fn read(args: &[String]) -> Result<Value> {
    let page = Some(first_page());
    if matches!(args, [action] if action == "catalog") {
        return Ok(to_value(
            list_datasets(ListDatasetsRequest { page }).await?,
        )?);
    }
    let [action, instrument, version, revision, start, end, rest @ ..] = args else {
        return Err(USAGE.into());
    };
    let key = Some(DatasetKey {
        version: version.clone(),
        instrument: instrument.clone(),
    });
    let range = Some(MarketRange {
        start_utc_us: Some(exact(start)?),
        end_utc_us: Some(exact(end)?),
    });
    let policy_revision = revision.clone();
    match (action.as_str(), rest) {
        ("quality", []) => Ok(to_value(
            inspect_quality(InspectQualityRequest {
                page,
                key,
                range,
                policy_revision,
            })
            .await?,
        )?),
        ("bars", [at, seq, extra @ ..]) if extra.len() <= 1 => {
            let query = BarQuery {
                key,
                range,
                policy_revision,
                timeframes: clocks(extra.first().map_or("1W,1D,4H,1H,15m,5m", String::as_str))?,
                cursor: Some(MarketCursor {
                    available_utc_us: Some(exact(at)?),
                    source_sequence: Some(exact(seq)?),
                }),
                advance_one_quote: false,
            };
            Ok(to_value(
                read_bars(ReadBarsRequest {
                    page,
                    query: Some(query),
                })
                .await?,
            )?)
        }
        _ => Err(USAGE.into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_positions_and_order() {
        assert_eq!(exact::<u64>("18446744073709551615").unwrap(), u64::MAX);
        assert_eq!(exact::<i64>("-9223372036854775808").unwrap(), i64::MIN);
        for invalid in ["-0", "+1", "01", "1.0", "18446744073709551616"] {
            assert!(exact::<u64>(invalid).is_err());
        }
        assert_eq!(clocks("5m,1D").unwrap(), [6, 2]);
        for invalid in ["", "5m,5m", "1m", "5m,"] {
            assert!(clocks(invalid).is_err());
        }
    }
}
