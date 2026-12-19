use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use crossbeam_channel::Receiver;
use git2::{Oid, Repository, Tree};
use rayon::prelude::*;

use crate::backend::{Backend, TraversalPolicy, WalkConfig};
use crate::error::DrillError;
use crate::filter::Filter;
use crate::{CommitBridge, FileChange, Hunk};

thread_local! {
    static GIT2_TLS: RefCell<Option<(usize, Repository)>> = const { RefCell::new(None) };
}

static NEXT_GIT2_WALK_ID: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(1);

fn with_git2_repo<R>(
    walk_id: usize,
    path: &str,
    f: impl FnOnce(&Repository) -> Result<R, DrillError>,
) -> Result<R, DrillError> {
    GIT2_TLS.with(|cell| {
        let mut borrow = cell.borrow_mut();
        let needs_init = match borrow.as_ref() {
            Some((id, _)) => *id != walk_id,
            None => true,
        };
        if needs_init {
            let repo = Repository::open(path)
                .map_err(|e| DrillError::new(format!("Failed to open repository: {}", e)))?;
            *borrow = Some((walk_id, repo));
        }
        let (_, repo) = borrow.as_ref().unwrap();
        f(repo)
    })
}

/// Computes per-file changes and total line additions/deletions between `parent_tree` and `commit_tree`.
fn extract_file_changes(
    commit_tree: &Tree,
    parent_tree: Option<&Tree>,
    repo: &Repository,
    track_renames: bool,
    include_stats: bool,
    include_hunks: bool,
) -> Result<((usize, usize), Vec<FileChange>), git2::Error> {
    let mut diff = repo.diff_tree_to_tree(parent_tree, Some(commit_tree), None)?;
    if track_renames {
        let mut find_opts = git2::DiffFindOptions::new();
        find_opts.renames(true);
        diff.find_similar(Some(&mut find_opts))?;
    }
    let num_deltas = diff.deltas().len();
    let mut acc = Vec::with_capacity(num_deltas);
    let mut total_additions = 0usize;
    let mut total_deletions = 0usize;

    if !include_stats && !include_hunks {
        for delta in diff.deltas() {
            let Some(path) = delta.new_file().path().or_else(|| delta.old_file().path()) else {
                continue;
            };
            let old_filename = if delta.status() == git2::Delta::Renamed {
                delta.old_file().path().map(|p| p.to_path_buf())
            } else {
                None
            };
            acc.push(FileChange {
                filename: path.to_path_buf(),
                old_filename,
                additions: 0,
                deletions: 0,
                hunks: None,
            });
        }
        return Ok(((0, 0), acc));
    }

    for idx in 0..num_deltas {
        let Some(patch) = git2::Patch::from_diff(&diff, idx)? else {
            continue;
        };

        let delta = patch.delta();
        let Some(path) = delta.new_file().path().or_else(|| delta.old_file().path()) else {
            continue;
        };
        let old_filename = if delta.status() == git2::Delta::Renamed {
            delta.old_file().path().map(|p| p.to_path_buf())
        } else {
            None
        };

        let (_, add, del) = patch.line_stats()?;
        total_additions += add;
        total_deletions += del;

        let hunks = if include_hunks {
            let num_hunks = patch.num_hunks();
            let mut hunk_vec = Vec::with_capacity(num_hunks);
            for h_idx in 0..num_hunks {
                let (hunk, num_lines) = patch.hunk(h_idx)?;
                let header = String::from_utf8_lossy(hunk.header()).into_owned();
                let mut lines = Vec::with_capacity(num_lines);
                for l_idx in 0..num_lines {
                    let line = patch.line_in_hunk(h_idx, l_idx)?;
                    let origin = line.origin();
                    let content = String::from_utf8_lossy(line.content());
                    if matches!(origin, '+' | '-' | ' ') {
                        lines.push(format!("{origin}{content}"));
                    } else {
                        lines.push(content.into_owned());
                    }
                }
                hunk_vec.push(Hunk {
                    old_start: hunk.old_start(),
                    old_lines: hunk.old_lines(),
                    new_start: hunk.new_start(),
                    new_lines: hunk.new_lines(),
                    header,
                    lines,
                });
            }
            Some(hunk_vec)
        } else {
            None
        };

        acc.push(FileChange {
            filename: path.to_path_buf(),
            old_filename,
            additions: add,
            deletions: del,
            hunks,
        });
    }

    Ok(((total_additions, total_deletions), acc))
}

/// Loads `oid`, checks `title_filter`, and returns its diff summary if it matches.
#[allow(clippy::too_many_arguments)]
fn process_commit<F: Filter + ?Sized>(
    repo: &Repository,
    repo_path: &Arc<PathBuf>,
    backend: Backend,
    oid: Oid,
    title_filter: &F,
    track_renames: bool,
    include_files: bool,
    include_stats: bool,
    only_merges: bool,
) -> Result<Option<CommitBridge>, DrillError> {
    let commit = repo.find_commit(oid)?;
    if only_merges && commit.parent_count() <= 1 {
        return Ok(None);
    }
    let title_str = commit.message().unwrap_or_default();
    if !title_filter.matches(title_str) {
        return Ok(None);
    }
    let title = title_str.to_string();

    let parents: Vec<String> = commit.parent_ids().map(|id| id.to_string()).collect();

    let ((add, del), files_changes) = if include_files {
        let tree = commit.tree()?;
        let parent_tree = if !parents.is_empty() {
            Some(commit.parent(0)?.tree()?)
        } else {
            None
        };
        extract_file_changes(
            &tree,
            parent_tree.as_ref(),
            repo,
            track_renames,
            include_stats,
            false,
        )?
    } else {
        ((0, 0), Vec::new())
    };

    Ok(Some(CommitBridge {
        oid: oid.to_string(),
        files_changes,
        repo_path: Arc::clone(repo_path),
        backend,
        include_files,
        include_stats,
        track_renames,
        timestamp_seconds: commit.time().seconds(),
        parents,
        title,
        total_additions: add,
        total_deletions: del,
    }))
}

/// Resolves a commit OID or revision spec to a commit `Oid`.
fn resolve_commit_oid(repo: &Repository, spec: &str) -> Result<Oid, DrillError> {
    let obj = repo
        .revparse_single(spec)
        .map_err(|e| DrillError::from_err(&format!("Invalid revision '{spec}'"), e))?;
    let commit = obj
        .peel_to_commit()
        .map_err(|e| DrillError::from_err(&format!("Revision '{spec}' is not a commit"), e))?;
    Ok(commit.id())
}

/// Collects commit OIDs in the optional `from..to` range (defaulting `to` to `HEAD`).
fn collect_oids(
    path: &str,
    from: Option<&str>,
    to: Option<&str>,
    traversal_policy: TraversalPolicy,
) -> Result<Vec<Oid>, DrillError> {
    let repo = Repository::open(path)
        .map_err(|e| DrillError::new(format!("Failed to open repository: {}", e)))?;

    let mut revwalk = repo.revwalk()?;
    if traversal_policy == TraversalPolicy::FirstParent {
        revwalk.set_sorting(git2::Sort::TIME)?;
        revwalk.simplify_first_parent()?;
    } else {
        revwalk.set_sorting(git2::Sort::NONE)?;
    }

    match to {
        Some(to_spec) => revwalk.push(resolve_commit_oid(&repo, to_spec)?)?,
        None => revwalk.push_head()?,
    }

    if let Some(from_spec) = from {
        revwalk.hide(resolve_commit_oid(&repo, from_spec)?)?;
    }

    let oids = revwalk.collect::<Result<Vec<Oid>, git2::Error>>()?;
    Ok(oids)
}

/// Original git2 backend using Rayon's `map_init`.
///
/// ```rust,no_run
/// use drill_rs::backend::git2_backend::walk_commits_map_init;
/// use drill_rs::filter::StringFilter;
///
/// let commits = walk_commits_map_init(".", &StringFilter::default(), false)?;
/// println!("Found {} commits", commits.len());
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_map_init<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    track_renames: bool,
) -> Result<Vec<CommitBridge>, DrillError> {
    let config = WalkConfig::default()
        .with_backend(crate::backend::Backend::Git2)
        .with_track_renames(track_renames);
    walk_commits_map_init_with_config(path, title_filter, &config)
}

pub fn walk_commits_map_init_with_config<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    config: &WalkConfig,
) -> Result<Vec<CommitBridge>, DrillError> {
    let oids = collect_oids(
        path,
        config.from.as_deref(),
        config.to.as_deref(),
        config.traversal_policy,
    )?;
    if oids.is_empty() {
        return Ok(Vec::new());
    }

    let repo_path = Arc::new(PathBuf::from(path));
    let walk_id = NEXT_GIT2_WALK_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let threads = rayon::current_num_threads().max(1);
    let chunk_size = oids.len().div_ceil(threads * 4).clamp(32, 256);

    let chunk_results: Result<Vec<Vec<CommitBridge>>, DrillError> = oids
        .par_chunks(chunk_size)
        .map(|chunk| {
            with_git2_repo(walk_id, path, |repo| {
                let mut local = Vec::new();
                for &oid in chunk {
                    if let Some(bridge) = process_commit(
                        repo,
                        &repo_path,
                        config.backend,
                        oid,
                        title_filter,
                        config.track_renames,
                        config.include_files,
                        config.include_stats,
                        config.only_merges,
                    )? {
                        local.push(bridge);
                    }
                }
                Ok(local)
            })
        })
        .collect();

    Ok(chunk_results?.into_iter().flatten().collect())
}

/// Streams commits in batches over a bounded lock-free channel using the `git2` backend.
pub fn stream_commits_git2_with_config(
    path: &str,
    config: &WalkConfig,
) -> Result<Receiver<Result<Vec<CommitBridge>, DrillError>>, DrillError> {
    let oids = collect_oids(
        path,
        config.from.as_deref(),
        config.to.as_deref(),
        config.traversal_policy,
    )?;
    let threads = rayon::current_num_threads().max(1);
    let (tx, rx) = crossbeam_channel::bounded(threads * 2);

    if oids.is_empty() {
        return Ok(rx);
    }

    let path_owned = path.to_string();
    let repo_path = Arc::new(PathBuf::from(path));
    let cfg = config.clone();
    let walk_id = NEXT_GIT2_WALK_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let chunk_size = oids.len().div_ceil(threads * 4).clamp(32, 256);

    rayon::spawn(move || {
        let default_filter = crate::filter::StringFilter::default();
        let title_filter: &(dyn Filter + Sync) = cfg
            .filter
            .as_deref()
            .map_or(&default_filter, |f| f as &(dyn Filter + Sync));
        let _ = oids
            .par_chunks(chunk_size)
            .try_for_each_with(tx, |sender, chunk| {
                let batch_res = with_git2_repo(walk_id, &path_owned, |repo| {
                    let mut local = Vec::new();
                    for &oid in chunk {
                        if let Some(bridge) = process_commit(
                            repo,
                            &repo_path,
                            cfg.backend,
                            oid,
                            title_filter,
                            cfg.track_renames,
                            cfg.include_files,
                            cfg.include_stats,
                            cfg.only_merges,
                        )? {
                            local.push(bridge);
                        }
                    }
                    Ok(local)
                });

                match batch_res {
                    Ok(batch) => {
                        if !batch.is_empty() && sender.send(Ok(batch)).is_err() {
                            return Err(());
                        }
                        Ok(())
                    }
                    Err(err) => {
                        let _ = sender.send(Err(err));
                        Err(())
                    }
                }
            });
    });

    Ok(rx)
}

thread_local! {
    static DIFF_GIT2_TLS: RefCell<Option<(PathBuf, Repository)>> = const { RefCell::new(None) };
}

fn with_diff_repo<R>(
    repo_path: &Path,
    f: impl FnOnce(&Repository) -> Result<R, DrillError>,
) -> Result<R, DrillError> {
    DIFF_GIT2_TLS.with(|cell| {
        let mut borrow = cell.borrow_mut();
        let needs_init = match borrow.as_ref() {
            Some((cached_path, _)) => cached_path.as_path() != repo_path,
            None => true,
        };
        if needs_init {
            let repo = Repository::open(repo_path)
                .map_err(|e| DrillError::new(format!("Failed to open repository: {e}")))?;
            *borrow = Some((repo_path.to_path_buf(), repo));
        }
        let (_, repo) = borrow.as_ref().unwrap();
        f(repo)
    })
}

/// Lazily diffs `commit_oid` against `target_oid` (or empty tree when `None`) using `git2`.
pub fn diff_commit(
    repo_path: &Path,
    commit_oid: &str,
    target_oid: Option<&str>,
    track_renames: bool,
    include_hunks: bool,
) -> Result<Vec<FileChange>, DrillError> {
    with_diff_repo(repo_path, |repo| {
        let commit_id = Oid::from_str(commit_oid)?;
        let commit = repo.find_commit(commit_id)?;
        let commit_tree = commit.tree()?;

        let target_tree = match target_oid {
            Some(t_oid) => {
                let tid = Oid::from_str(t_oid)?;
                Some(repo.find_commit(tid)?.tree()?)
            }
            None => None,
        };

        let (_, files) = extract_file_changes(
            &commit_tree,
            target_tree.as_ref(),
            repo,
            track_renames,
            true,
            include_hunks,
        )?;
        Ok(files)
    })
}
