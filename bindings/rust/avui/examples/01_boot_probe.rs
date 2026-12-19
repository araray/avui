//! Boot probe: ABI version gate, runtime creation with an explicit app id,
//! app-id roundtrip, a quiescent drain, and explicit runtime destruction.
//!
//! Run with: cargo run -p avui --example 01_boot_probe --quiet

use avui::{Runtime, RuntimeOptions};

fn main() -> Result<(), avui::Error> {
    println!("avui boot probe");

    let packed = avui::abi_version();
    let (major, minor) = avui::abi_major_minor();
    assert_eq!(packed, 65536, "packed ABI version must be 1.0");
    assert_eq!((major, minor), (1, 0), "decoded ABI version must be 1.0");
    println!("abi ok packed={packed} major={major} minor={minor}");

    assert!(avui::is_compatible(), "loaded avui_c ABI is incompatible");
    println!("compatibility ok runtime={major}.{minor}");

    let app_id = b"avui-examples/boot-probe".to_vec();
    assert_eq!(app_id.len(), 24);
    let runtime =
        Runtime::with_options(RuntimeOptions::new().app_id("avui-examples/boot-probe"))?;
    println!("runtime ok created");

    let roundtrip = runtime.app_id()?;
    assert_eq!(roundtrip, app_id, "app id roundtrip must be byte-exact");
    println!("app-id ok roundtrip {}", String::from_utf8_lossy(&roundtrip));

    let drained = runtime.drain(4096)?;
    assert_eq!(drained, 0, "a fresh runtime must have an empty queue");
    println!("drain ok messages={drained}");

    drop(runtime); // explicit destruction before the destroyed line
    println!("runtime ok destroyed");

    println!("boot probe ok");
    Ok(())
}
