fn main() {
    let spec = "../contracts/proto/pythia_api/v1/platform.proto";
    println!("cargo:rerun-if-changed={spec}");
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
    client
        .compile_protos(&[spec], &["../contracts/proto"])
        .expect("generate v1 client");
}
