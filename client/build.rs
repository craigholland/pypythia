fn main() {
    let spec = "../contracts/proto/pythia_api/v1/platform.proto";
    println!("cargo:rerun-if-changed={spec}");
    std::env::set_var("PROTOC", protoc_bin_vendored::protoc_bin_path().unwrap());
    tonic_prost_build::configure()
        .build_server(false)
        .type_attribute(".", "#[derive(serde::Serialize,serde::Deserialize)]")
        .message_attribute(".pythia.v1.Submission", "#[serde(deny_unknown_fields)]")
        .compile_protos(&[spec], &["../contracts/proto"])
        .expect("generate v1 client");
}
