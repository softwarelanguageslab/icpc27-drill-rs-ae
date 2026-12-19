# Examples

This directory contains usage examples for `drill-rs` in both pure Rust and Python, along with a helper script to generate a small mock Git repository.

## 1. Create a mock repository

```bash
./examples/setup_mock_repo.sh /tmp/drill-rs-mock-repo
```

The script creates a repository with 5 commits (including a file rename so `track_renames` can be observed).

## 2. Run the pure Rust examples

```bash
cargo run --example basic_walk -- /tmp/drill-rs-mock-repo
cargo run --example filter_and_backends -- /tmp/drill-rs-mock-repo
cargo run --example rule_filter
cargo run --example streaming_walk -- /tmp/drill-rs-mock-repo
```

## 3. Run the Python examples

Make sure `drill_rs` is installed in your Python environment (for example via `maturin develop --release`), then run:

```bash
python examples/python/basic_walk.py /tmp/drill-rs-mock-repo
python examples/python/filter_and_backends.py /tmp/drill-rs-mock-repo
python examples/python/rule_filter.py
python examples/python/streaming_walk.py /tmp/drill-rs-mock-repo
```
