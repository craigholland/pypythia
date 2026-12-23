fn main() {
    for input in [
        "../tools/contracts.py",
        "../tools/contract-release.json",
        "../pyproject.toml",
        "../uv.lock",
        "../.venv/Lib/site-packages/pythia_api",
        "../.venv/Lib/site-packages/pypythia_grpc-1.0.0.dist-info/METADATA",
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
    client
        .compile_protos(&[spec], &["../contracts/proto"])
        .expect("generate v1 client");
}
