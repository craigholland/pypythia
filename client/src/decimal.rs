//! JSON mapping for the new 64-bit fields. Protobuf retains native integers.
use serde::{de::Error, Deserialize, Deserializer, Serializer};
use std::{fmt::Display, str::FromStr};

pub fn serialize<S: Serializer, T: Display>(value: &T, s: S) -> Result<S::Ok, S::Error> {
    s.collect_str(value)
}

fn parse<T: FromStr + Display, E: Error>(text: &str) -> Result<T, E> {
    text.parse::<T>()
        .ok()
        .filter(|n| n.to_string() == text)
        .ok_or_else(|| E::custom("expected a canonical decimal integer"))
}

pub fn deserialize<'de, D: Deserializer<'de>, T: FromStr + Display>(d: D) -> Result<T, D::Error> {
    parse(&String::deserialize(d)?)
}

pub mod optional {
    use super::*;

    pub fn serialize<S: Serializer, T: Display>(
        value: &Option<T>,
        s: S,
    ) -> Result<S::Ok, S::Error> {
        match value {
            Some(n) => s.collect_str(n),
            None => s.serialize_none(),
        }
    }

    pub fn deserialize<'de, D: Deserializer<'de>, T: FromStr + Display>(
        d: D,
    ) -> Result<Option<T>, D::Error> {
        Option::<String>::deserialize(d)?
            .as_deref()
            .map(parse)
            .transpose()
    }
}
