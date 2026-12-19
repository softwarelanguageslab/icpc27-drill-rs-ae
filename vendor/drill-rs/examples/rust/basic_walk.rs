use std::env;
use std::process;

use drill_rs::filter::StringFilter;
use drill_rs::{Git2, MergeHandling, walk_commits_impl};

fn main() {
    let repo_path = env::args().nth(1).unwrap_or_else(|| {
        eprintln!("Usage: cargo run --example basic_walk -- <repo-path>");
        process::exit(1);
    });

    let commits =
        walk_commits_impl::<Git2>(&repo_path, &StringFilter::default()).unwrap_or_else(|err| {
            eprintln!("Failed to walk repository '{repo_path}': {err}");
            process::exit(1);
        });

    println!("Found {} commits in {repo_path}\n", commits.len());

    for commit in &commits {
        let subject = commit.title.lines().next().unwrap_or("");
        let stat = commit.churn_with(MergeHandling::FirstParent).unwrap();
        println!(
            "{} | ts={} | +{} -{} | {}",
            &commit.oid[..7.min(commit.oid.len())],
            commit.timestamp_seconds,
            stat.additions,
            stat.deletions,
            subject
        );

        let target = if commit.parents.is_empty() {
            None
        } else {
            Some("parent")
        };
        for fc in commit.diff_with(target, false, None).unwrap_or_default() {
            println!(
                "  {} (+{} -{})",
                fc.filename.display(),
                fc.additions,
                fc.deletions
            );
        }
    }
}
