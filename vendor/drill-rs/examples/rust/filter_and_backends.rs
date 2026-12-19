use std::env;
use std::process;

use drill_rs::MergeHandling;
use drill_rs::backend::{Backend, WalkConfig, walk_commits_with_config};
use drill_rs::filter::StringFilter;

fn main() {
    let repo_path = env::args().nth(1).unwrap_or_else(|| {
        eprintln!("Usage: cargo run --example filter_and_backends -- <repo-path>");
        process::exit(1);
    });

    // Case-insensitive keyword filter matching "fix" or "refactor".
    let filter = StringFilter::new(false, vec!["fix".to_string(), "refactor".to_string()]);

    for backend in [Backend::Git2, Backend::Gix] {
        let config = WalkConfig::new()
            .with_backend(backend)
            .with_track_renames(true)
            .with_num_threads(Some(2));
        let commits = walk_commits_with_config(&repo_path, &filter, &config).unwrap_or_else(|err| {
            eprintln!("Backend '{}' failed: {err}", backend.as_str());
            process::exit(1);
        });

        println!(
            "=== Backend: {} ({} matching commits) ===",
            backend.as_str(),
            commits.len()
        );

        for commit in &commits {
            let subject = commit.title.lines().next().unwrap_or("");
            let stat = commit.churn_with(MergeHandling::FirstParent).unwrap();
            println!(
                "  {} (+{} -{}): {}",
                &commit.oid[..7.min(commit.oid.len())],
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
                match &fc.old_filename {
                    Some(old) => println!(
                        "    {} -> {} (+{} -{})",
                        old.display(),
                        fc.filename.display(),
                        fc.additions,
                        fc.deletions
                    ),
                    None => println!(
                        "    {} (+{} -{})",
                        fc.filename.display(),
                        fc.additions,
                        fc.deletions
                    ),
                }
            }
        }
        println!();
    }
}
