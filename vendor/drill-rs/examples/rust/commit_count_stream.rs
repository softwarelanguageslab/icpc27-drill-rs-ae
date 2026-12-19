use std::env;
use std::process;

use drill_rs::backend::{Backend, WalkConfig, stream_commits_with_config};

fn main() {
    let repo_path = env::args().nth(1).unwrap_or_else(|| {
        eprintln!("Usage: commit_count_stream <repo-path>");
        process::exit(1);
    });

    let config = WalkConfig::new()
        .with_backend(Backend::Gix)
        .with_include_files(false)
        .with_include_stats(false);

    let rx = stream_commits_with_config(&repo_path, &config).unwrap_or_else(|err| {
        eprintln!("Failed to start commit stream for '{repo_path}': {err}");
        process::exit(1);
    });

    let mut total_commits = 0usize;
    for batch_res in rx {
        let batch = batch_res.unwrap_or_else(|err| {
            eprintln!("Stream error: {err}");
            process::exit(1);
        });
        total_commits += batch.len();
    }

    println!("{total_commits}");
}
