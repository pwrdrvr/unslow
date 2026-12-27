//! Check the long request run independently with 128-bit intermediates.
fn main() {
    let modulo = 1_u128 << 64;
    let mut sum = 0;
    for index in 1..=1_048_576_u128 {
        let mut x = index;
        for _ in 0..24 {
            let next = (1_664_525 * x + 1_013_904_223) % modulo;
            x = next % (1 << 53) * 2048 + next / (1 << 53);
        }
        sum = (sum + x) % modulo;
    }
    println!("1048576,24,{sum}");
}
