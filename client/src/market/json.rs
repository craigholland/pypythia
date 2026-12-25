//! Opaque page tokens and symbolic enum names in the native JSON projection.
use crate::wire::{bar_series, market_bar, market_gap, monthly_quality, MarketTimeframe};
use serde::{de::Error, Deserialize, Deserializer, Serialize, Serializer};

pub mod token {
    use super::*;
    use base64::{engine::general_purpose::STANDARD, Engine};

    pub fn serialize<S: Serializer>(bytes: &[u8], s: S) -> Result<S::Ok, S::Error> {
        s.serialize_str(&STANDARD.encode(bytes))
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<u8>, D::Error> {
        STANDARD
            .decode(String::deserialize(d)?)
            .map_err(D::Error::custom)
    }
}

// prost stores enum fields as i32. Use the generated names, never numeric
// fallbacks for unrecognized values.
macro_rules! symbol {
    ($module:ident, $kind:ty) => {
        pub mod $module {
            use super::*;
            pub fn serialize<S: Serializer>(n: &i32, s: S) -> Result<S::Ok, S::Error> {
                let value = <$kind>::try_from(*n).map_err(serde::ser::Error::custom)?;
                s.serialize_str(value.as_str_name())
            }
            pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<i32, D::Error> {
                <$kind>::from_str_name(&String::deserialize(d)?)
                    .map(i32::from)
                    .ok_or_else(|| D::Error::custom("Unknown market enum"))
            }
        }
    };
}

symbol!(clock, MarketTimeframe);
symbol!(coverage, bar_series::Coverage);
symbol!(status, market_bar::Status);
symbol!(reason, market_gap::Reason);
symbol!(disposition, monthly_quality::Disposition);

pub mod clocks {
    use super::*;

    pub fn serialize<S: Serializer>(values: &[i32], s: S) -> Result<S::Ok, S::Error> {
        values
            .iter()
            .map(|&n| MarketTimeframe::try_from(n).map(|v| v.as_str_name()))
            .collect::<Result<Vec<_>, _>>()
            .map_err(serde::ser::Error::custom)?
            .serialize(s)
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<i32>, D::Error> {
        Vec::<String>::deserialize(d)?
            .iter()
            .map(|name| {
                MarketTimeframe::from_str_name(name)
                    .map(i32::from)
                    .ok_or_else(|| D::Error::custom("Unknown market clock"))
            })
            .collect()
    }
}
