use std::env;
use std::process;

use drill_rs::MergeHandling;
use drill_rs::backend::{Backend, WalkConfig, stream_commits_with_config};
use drill_rs::filter::StringFilter;

fn main() {
    let repo_path = env::args().nth(1).unwrap_or_else(|| {
        eprintln!("Usage: cargo run --example streaming_walk -- <repo-path>");
        process::exit(1);
    });

    let config = WalkConfig::new()
        .with_backend(Backend::Gix)
        .with_filter(StringFilter::new(
            false,
            vec!["fix".to_string(), "feat".to_string()],
        ));

    let rx = stream_commits_with_config(&repo_path, &config).unwrap_or_else(|err| {
        eprintln!("Failed to start commit stream for '{repo_path}': {err}");
        process::exit(1);
    });

    let mut total_commits = 0usize;
    let mut total_files = 0usize;
    let mut total_additions = 0usize;
    let mut total_deletions = 0usize;

    for batch_res in rx {
        let batch = batch_res.unwrap_or_else(|err| {
            eprintln!("Stream error: {err}");
            process::exit(1);
        });

        for commit in batch {
            let stat = commit.churn_with(MergeHandling::FirstParent).unwrap();
            total_commits += 1;
            total_files += stat.files_changed;
            total_additions += stat.additions;
            total_deletions += stat.deletions;

            let subject = commit.title.lines().next().unwrap_or("");
            println!(
                "{} | files={} | +{} -{} | {}",
                &commit.oid[..7.min(commit.oid.len())],
                stat.files_changed,
                stat.additions,
                stat.deletions,
                subject
            );
        }
    }

    println!(
        "\nStreamed {total_commits} matching commits ({total_files} file changes, +{total_additions}/-{total_deletions})"
    );
}
