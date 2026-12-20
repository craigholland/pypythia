#[tokio::main(flavor = "current_thread")]
async fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let action = args.first().map(String::as_str).unwrap_or("status");
    let label = args.get(1).map(String::as_str).unwrap_or("");
    let executor = args.get(2).map(String::as_str).unwrap_or("cpu");
    if (action != "diagnose" && args.len() > 1) || args.len() > 3 || action == "open" {
        eprintln!("Unexpected arguments");
        std::process::exit(2);
    }
    match pythia_client::execute(action, label, executor).await {
        Ok(data) => println!("{data}"),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
