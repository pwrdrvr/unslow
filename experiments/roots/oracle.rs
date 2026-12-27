//! Independent fixed-work sums. Reduce and rotate in a wider type.
fn main() {
    let modulus = 1_u128 << 64;
    for (jobs, rounds) in [(131072, 32), (65536, 1024), (6912, 18000), (1536, 120000)] {
        let mut total = 0;
        for i in 1..=jobs {
            let mut x = i as u128;
            for _ in 0..rounds {
                let n = (1664525 * x + 1013904223) % modulus;
                x = n % (1 << 53) * 2048 + n / (1 << 53);
            }
            total = (total + x) % modulus;
        }
        println!("{jobs},{rounds},{total}");
    }
}
