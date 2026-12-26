// The application module changes only its import.
use unslow as tokio;
include!("shared/round_trip.rs");

fn main() -> std::io::Result<()> {
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()?;
    let answer = rt.block_on(round_trip());
    assert_eq!(answer, 42);
    println!("response = {answer}");
    Ok(())
}
