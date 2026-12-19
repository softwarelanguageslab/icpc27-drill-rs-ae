use std::env;
use std::process;

use drill_rs::MergeHandling;
use drill_rs::backend::{Backend, WalkConfig};

fn main() {
    let repo_path = env::args().nth(1).unwrap_or_else(|| {
        eprintln!("Usage: cargo run --example evil_merge_analysis -- <repo-path>");
        process::exit(1);
    });

    let entries = WalkConfig::new()
        .with_backend(Backend::Gix)
        .par_map(&repo_path, |commit| {
            let (adds, dels) = commit
                .churn_with(MergeHandling::Net)
                .map(|s| (s.additions, s.deletions))
                .unwrap_or((0, 0));
            let evil_oid = (commit.is_merge() && (adds > 0 || dels > 0))
                .then(|| commit.short_oid().to_string());
            (evil_oid, adds, dels)
        })
        .unwrap_or_else(|err| {
            eprintln!("Failed to walk repository '{repo_path}': {err}");
            process::exit(1);
        });

    println!("Found {} commits in {repo_path}\n", entries.len());

    let (mut evil_adds, mut evil_dels) = (0usize, 0usize);
    for (evil_oid, adds, dels) in entries {
        if let Some(oid) = evil_oid {
            println!("Commit {oid} is an evil merge commit");
        }
        evil_adds += adds;
        evil_dels += dels;
    }
    println!("\nTotal additions: {evil_adds}, total deletions: {evil_dels}");
}
