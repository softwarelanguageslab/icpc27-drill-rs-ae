use std::env;
use std::process;

use drill_rs::backend::{WalkConfig, walk_commits_with_config};
use drill_rs::filter::StringFilter;

fn main() {
    let mut args = env::args().skip(1);
    let repo_path = args.next().unwrap_or_else(|| {
        eprintln!("Usage: cargo run --example range_walk -- <repo-path> [from-oid] [to-oid]");
        process::exit(1);
    });
    let from_oid = args.next();
    let to_oid = args.next();

    let config = WalkConfig::new()
        .with_from(from_oid.as_deref())
        .with_to(to_oid.as_deref());

    let commits =
        walk_commits_with_config(&repo_path, &StringFilter::default(), &config).unwrap_or_else(
            |err| {
                eprintln!("Error walking commits: {err}");
                process::exit(1);
            },
        );

    println!(
        "Found {} commits in range from={:?} to={:?}",
        commits.len(),
        from_oid,
        to_oid
    );

    for commit in commits.iter().take(10) {
        let subject = commit.title.lines().next().unwrap_or("");
        println!(
            "{} | {} | +{} -{} | {}",
            &commit.oid[..7.min(commit.oid.len())],
            commit.timestamp_seconds,
            commit.total_additions,
            commit.total_deletions,
            subject
        );
    }
}
