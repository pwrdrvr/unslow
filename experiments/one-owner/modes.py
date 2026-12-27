"""Keep the client and timing loops verbatim, with six runtime setups."""

import argparse
from pathlib import Path
from hashlib import sha256
from plans import bench

CLIENT = "8b729d6622f6b0a3d19bdad641f8d9630120e2d7d5358ea01ca5b74a21f1cfc0"


def prepare(source, target):
    original = source.read_bytes()
    bench.require(sha256(original).hexdigest() == CLIENT, "client changed")
    text = original.decode().replace(
        "workers.parse().unwrap();", "workers.parse::<usize>().unwrap();"
    )
    start = text.index("    match arm.as_str() {")
    end = text.index("            measure(\n", start)
    text = (
        text[:start]
        + """    assert_eq!(n, 1);
    match arm.as_str() {
        "stock" | "stock-ct" => {
            let mut b = if arm == "stock" {
                let mut config = tokio::runtime::Builder::new_multi_thread();
                config.worker_threads(1);
                config
            } else {
                tokio::runtime::Builder::new_current_thread()
            };
            let rt = b.enable_all().build().unwrap();
            assert_eq!(rt.metrics().num_workers(), 1);
            measure(case, |c| stock::run(&rt, c), || [0; 7]);
        }
        "owner" | "owner-ct" | "separate" | "reserve" => {
            let (mut b, physical) = match arm.as_str() {
                "owner-ct" | "separate" => {
                    let mut config = unslow::Builder::new_current_thread();
                    config.separate_driver(arm == "separate");
                    (config, 0)
                }
                _ => {
                    let count = if arm == "reserve" { 4 } else { 1 };
                    let mut config = unslow::Builder::new_multi_thread();
                    config.cpu_budget(1).worker_threads(count);
                    (config, count)
                }
            };
            let rt = b.enable_all().build().unwrap();
            assert_eq!((rt.metrics().worker_threads, rt.metrics().owners), (physical, 1));
"""
        + text[end:]
    )
    bench.require(text.split("fn main()")[0].encode() == original.split(b"fn main()")[0], "body")
    target.write_text(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path, nargs=2, required=True, metavar=("ORIGINAL", "NEW"))
    prepare(*parser.parse_args().prepare)
