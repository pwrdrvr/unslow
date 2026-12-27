//! Eight-line price quotes. Price lookup is a real call to a second
//! process. No timers or sleeps stand in for the dependency.
use bytes::Bytes;
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

const LINES: usize = 8;
const N: usize = 4096;
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Order {
    id: u64,
    member: bool,
    items: [Item; LINES],
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Item {
    sku: String,
    quantity: u32,
}
#[derive(Serialize)]
struct Quote {
    id: u64,
    subtotal: u64,
    discount: u64,
    tax: u64,
    total: u64,
}
pub struct Prices(pub [u32; N]);

impl Prices {
    pub fn new() -> Self {
        Self(std::array::from_fn(|i| 100 + (313 * i as u32 + 3) % 5000))
    }

    // One fixed-width RPC per basket, request id followed by eight indices.
    pub async fn serve(&self, mut stream: TcpStream) -> u64 {
        let mut calls = 0;
        let mut request = [0u8; 8 + LINES * 2];
        let mut response = [0u8; 8 + LINES * 4];
        while stream.read(&mut request[..1]).await.unwrap() != 0 {
            stream.read_exact(&mut request[1..]).await.unwrap();
            response[..8].copy_from_slice(&request[..8]);
            for (key, price) in request[8..]
                .chunks_exact(2)
                .zip(response[8..].chunks_exact_mut(4))
            {
                let sku = u16::from_be_bytes(key.try_into().unwrap()) as usize;
                price.copy_from_slice(&self.0[sku].to_be_bytes());
            }
            stream.write_all(&response).await.unwrap();
            calls += 1;
        }
        calls
    }
}

#[derive(Clone, Copy)]
pub struct Line {
    quantity: u32,
    price: u32,
    member: bool,
}
impl Line {
    pub fn totals(self) -> (u64, u64) {
        let gross = u64::from(self.quantity) * u64::from(self.price);
        let percentage =
            (if self.member { 3 } else { 0 }) + (if self.quantity >= 6 { 5 } else { 0 });
        (gross, gross * percentage / 100)
    }
}
impl Order {
    pub async fn lookup(&self, stream: &mut TcpStream) -> [Line; LINES] {
        let mut request = [0u8; 8 + LINES * 2];
        request[..8].copy_from_slice(&self.id.to_be_bytes());
        for (item, slot) in self.items.iter().zip(request[8..].chunks_exact_mut(2)) {
            assert!((1..=20).contains(&item.quantity));
            let index: u16 = item.sku.strip_prefix("SKU-").unwrap().parse().unwrap();
            assert!(usize::from(index) < N);
            slot.copy_from_slice(&index.to_be_bytes());
        }
        stream.write_all(&request).await.unwrap();
        let mut response = [0u8; 8 + LINES * 4];
        stream.read_exact(&mut response).await.unwrap();
        assert_eq!(&response[..8], &self.id.to_be_bytes());
        std::array::from_fn(|i| {
            let pos = 8 + i * 4;
            Line {
                quantity: self.items[i].quantity,
                member: self.member,
                price: u32::from_be_bytes(response[pos..pos + 4].try_into().unwrap()),
            }
        })
    }

    pub fn finish(&self, subtotal: u64, discount: u64) -> Bytes {
        let net = subtotal - discount;
        let tax = (net * 725 + 5000) / 10000;
        serde_json::to_vec(&Quote {
            id: self.id,
            subtotal,
            discount,
            tax,
            total: net + tax,
        })
        .unwrap()
        .into()
    }
}

// Independent wire fixtures made before warmup. The client neither
// deserializes Order nor calls any method on Line, Prices or Quote.
pub fn fixture(id: u64) -> (Bytes, Bytes) {
    let mut subtotal = 0;
    let mut discount = 0;
    let member = id.is_multiple_of(3);
    let items: Vec<_> = (0..8)
        .map(|i| {
            let key = (id * 41 + i * 137) % 4096;
            let count = (id + i * 3) % 11 + 1;
            let cents = count * (100 + (key * 313 + 3) % 5000);
            let percent = match (member, count > 5) {
                (true, true) => 8,
                (true, false) => 3,
                (false, true) => 5,
                _ => 0,
            };
            subtotal += cents;
            discount += cents * percent / 100;
            format!(r#"{{"sku":"SKU-{key:04}","quantity":{count}}}"#)
        })
        .collect();
    let tax = ((subtotal - discount) * 29 + 200) / 400;
    let total = subtotal + tax - discount;
    let lines = items.join(",");
    let req = format!(r#"{{"id":{id},"member":{member},"items":[{lines}]}}"#);
    let res = format!(
        r#"{{"id":{id},"subtotal":{subtotal},"discount":{discount},"tax":{tax},"total":{total}}}"#
    );
    (req.into(), res.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_catalog_entry_and_promotion() {
        let prices = Prices::new();
        for i in 0..4096 {
            let (body, expected) = fixture(i);
            let order: Order = serde_json::from_slice(&body).unwrap();
            let (mut subtotal, mut discount) = (0, 0);
            for item in &order.items {
                let index: usize = item.sku[4..].parse().unwrap();
                let line = Line {
                    price: prices.0[index],
                    quantity: item.quantity,
                    member: order.member,
                };
                let (gross, rebate) = line.totals();
                subtotal += gross;
                discount += rebate;
            }
            assert_eq!(order.finish(subtotal, discount), expected);
            assert_ne!(order.finish(subtotal + 1, discount), expected);
        }
    }
}
