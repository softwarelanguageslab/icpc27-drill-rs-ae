use std::cell::RefCell;
use std::ops::ControlFlow;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use crossbeam_channel::Receiver;
use gix::ObjectId;
use gix::bstr::ByteSlice;
use gix::objs::FindExt;
use gix::prelude::ObjectIdExt;
use rayon::prelude::*;

use crate::backend::{Backend, TraversalPolicy, WalkConfig};
use crate::error::DrillError;
use crate::filter::Filter;
use crate::{CommitBridge, FileChange, Hunk};

/// Per-worker reusable state & scratch arena to eliminate heap allocations in the hot loop.
struct GixWorkerState {
    repo: gix::Repository,
    resource_cache: gix::diff::blob::Platform,
    commit_buf: Vec<u8>,
    parent_buf: Vec<u8>,
    last_parent: Option<(ObjectId, ObjectId)>,
}

impl GixWorkerState {
    fn new(sync_repo: &gix::ThreadSafeRepository) -> Result<Self, DrillError> {
        let mut repo = sync_repo.to_thread_local();
        repo.object_cache_size_if_unset(4 * 1024 * 1024);
        let resource_cache = repo
            .diff_resource_cache_for_tree_diff()
            .map_err(|e| DrillError::from_err("gix diff_resource_cache failed", e))?;
        Ok(Self {
            repo,
            resource_cache,
            commit_buf: Vec::with_capacity(2048),
            parent_buf: Vec::with_capacity(2048),
            last_parent: None,
        })
    }
}

#[derive(Default)]
struct GixHunkCollector {
    hunks: Vec<Hunk>,
}

impl gix::diff::blob::unified_diff::ConsumeHunk for GixHunkCollector {
    type Out = Vec<Hunk>;

    fn consume_hunk(
        &mut self,
        header: gix::diff::blob::unified_diff::HunkHeader,
        lines: &[(gix::diff::blob::unified_diff::DiffLineKind, &[u8])],
    ) -> std::io::Result<()> {
        use gix::diff::blob::unified_diff::DiffLineKind;
        let header_str = format!(
            "@@ -{},{} +{},{} @@\n",
            header.before_hunk_start,
            header.before_hunk_len,
            header.after_hunk_start,
            header.after_hunk_len
        );
        let mut out_lines = Vec::with_capacity(lines.len());
        for (kind, raw) in lines {
            let prefix = match kind {
                DiffLineKind::Add => '+',
                DiffLineKind::Remove => '-',
                DiffLineKind::Context => ' ',
            };
            let content = String::from_utf8_lossy(raw);
            out_lines.push(format!("{prefix}{content}"));
        }
        self.hunks.push(Hunk {
            old_start: header.before_hunk_start,
            old_lines: header.before_hunk_len,
            new_start: header.after_hunk_start,
            new_lines: header.after_hunk_len,
            header: header_str,
            lines: out_lines,
        });
        Ok(())
    }

    fn finish(self) -> Self::Out {
        self.hunks
    }
}

/// Computes per-file changes and total line additions/deletions between `parent_tree` and `commit_tree`.
fn extract_file_changes(
    commit_tree: &gix::Tree<'_>,
    parent_tree: &gix::Tree<'_>,
    resource_cache: &mut gix::diff::blob::Platform,
    track_renames: bool,
    include_stats: bool,
    include_hunks: bool,
) -> Result<((usize, usize), Vec<FileChange>), DrillError> {
    let mut acc = Vec::new();
    let mut total_additions = 0usize;
    let mut total_deletions = 0usize;

    let mut platform = parent_tree
        .changes()
        .map_err(|e| DrillError::from_err("gix tree changes init failed", e))?;
    let rewrites = track_renames.then(gix::diff::Rewrites::default);
    platform.options(|opts| {
        opts.track_path().track_rewrites(rewrites);
    });

    platform
        .for_each_to_obtain_tree(commit_tree, |change| {
            // Skip tree entries if any appear; git2 diff_tree_to_tree reports file-level deltas only.
            if change.entry_mode().is_tree() {
                return Ok(ControlFlow::Continue(()));
            }

            let old_filename = match &change {
                gix::object::tree::diff::Change::Rewrite {
                    source_location,
                    copy: false,
                    ..
                } => Some(PathBuf::from(source_location.to_str_lossy().into_owned())),
                _ => None,
            };

            let location = change.location();
            let path = PathBuf::from(location.to_str_lossy().into_owned());

            let (add, del, hunks) = if include_hunks {
                let mut res = (0usize, 0usize, Some(Vec::new()));
                if let Ok(blob_platform) = change.diff(resource_cache) {
                    blob_platform.resource_cache.options.skip_internal_diff_if_external_is_configured = false;
                    if let Ok(prep) = blob_platform.resource_cache.prepare_diff()
                        && let gix::diff::blob::platform::prepare_diff::Operation::InternalDiff { algorithm } =
                            prep.operation
                    {
                        let input = prep.interned_input();
                        let diff = gix::diff::blob::Diff::compute(algorithm, &input);
                        let add_cnt = diff.count_additions() as usize;
                        let del_cnt = diff.count_removals() as usize;
                        let collected = gix::diff::blob::UnifiedDiff::new(
                            &diff,
                            &input,
                            GixHunkCollector::default(),
                            gix::diff::blob::unified_diff::ContextSize::symmetrical(3),
                        )
                        .consume()
                        .unwrap_or_default();
                        res = (add_cnt, del_cnt, Some(collected));
                    }
                }
                resource_cache.clear_resource_cache_keep_allocation();
                res
            } else if include_stats {
                let counts = match change
                    .diff(resource_cache)
                    .ok()
                    .and_then(|mut blob_platform| blob_platform.line_counts().ok())
                    .flatten()
                {
                    Some(counts) => (counts.insertions as usize, counts.removals as usize),
                    // Binary files / non-text entries: git2 still records the delta with (0, 0) line stats.
                    None => (0, 0),
                };
                resource_cache.clear_resource_cache_keep_allocation();
                (counts.0, counts.1, None)
            } else {
                (0, 0, None)
            };

            total_additions += add;
            total_deletions += del;
            acc.push(FileChange {
                filename: path,
                old_filename,
                additions: add,
                deletions: del,
                hunks,
            });

            Ok(ControlFlow::Continue(()))
        })
        .map_err(|e| DrillError::from_err("gix tree diff failed", e))?;

    Ok(((total_additions, total_deletions), acc))
}

/// Loads `oid` into `state.commit_buf` (reusing its capacity), checks `title_filter` with zero heap
/// allocations on rejected commits, and reuses adjacent parent tree OIDs in linear history.
#[allow(clippy::too_many_arguments)]
fn process_commit<F: Filter + ?Sized>(
    state: &mut GixWorkerState,
    repo_path: &Arc<PathBuf>,
    oid: ObjectId,
    title_filter: &F,
    track_renames: bool,
    include_files: bool,
    include_stats: bool,
    only_merges: bool,
) -> Result<Option<CommitBridge>, DrillError> {
    let commit_iter = state
        .repo
        .objects
        .find_commit_iter(&oid, &mut state.commit_buf)
        .map_err(|e| DrillError::from_err("gix find_commit_iter failed", e))?;

    let mut tree_id: Option<ObjectId> = None;
    let mut first_parent_id: Option<ObjectId> = None;
    let mut parents: Vec<String> = Vec::new();
    let mut timestamp_seconds: i64 = 0;
    let mut raw_msg: &[u8] = &[];

    for token_res in commit_iter {
        use gix::objs::commit::ref_iter::Token;
        match token_res.map_err(|e| DrillError::from_err("gix commit decode failed", e))? {
            Token::Tree { id } => tree_id = Some(id),
            Token::Parent { id } => {
                parents.push(id.to_string());
                if first_parent_id.is_none() {
                    first_parent_id = Some(id);
                }
            }
            Token::Author { .. } | Token::ExtraHeader(_) | Token::Encoding(_) => {}
            Token::Committer { signature } => {
                timestamp_seconds = signature.seconds();
            }
            Token::Message(msg) => {
                raw_msg = msg;
                break;
            }
        }
    }

    if only_merges && parents.len() <= 1 {
        state.last_parent = None;
        return Ok(None);
    }

    let commit_tree_id =
        tree_id.ok_or_else(|| DrillError::new("gix commit missing tree header"))?;

    // Cache this commit's tree OID in case the previous commit in the chunk has `oid` as its parent,
    // or check if this commit's tree OID was already resolved when it was a parent.
    // Match git2::Commit::message().unwrap_or_default(): valid UTF-8 or empty string.
    let title_str = raw_msg.to_str().unwrap_or_default();
    if !title_filter.matches(title_str) {
        state.last_parent = None;
        return Ok(None);
    }
    let title = title_str.to_string();

    let ((add, del), files_changes) = if include_files {
        let commit_tree = commit_tree_id
            .attach(&state.repo)
            .object()
            .map_err(|e| DrillError::from_err("gix commit tree lookup failed", e))?
            .into_tree();

        let parent_tree = match first_parent_id {
            Some(parent_id) => {
                let parent_tree_id = match state.last_parent {
                    Some((cached_oid, cached_tree_id)) if cached_oid == parent_id => cached_tree_id,
                    _ => {
                        let mut p_iter = state
                            .repo
                            .objects
                            .find_commit_iter(&parent_id, &mut state.parent_buf)
                            .map_err(|e| {
                                DrillError::from_err("gix find parent commit failed", e)
                            })?;
                        p_iter
                            .tree_id()
                            .map_err(|e| DrillError::from_err("gix parent tree_id failed", e))?
                    }
                };
                state.last_parent = Some((parent_id, parent_tree_id));
                parent_tree_id
                    .attach(&state.repo)
                    .object()
                    .map_err(|e| DrillError::from_err("gix parent tree lookup failed", e))?
                    .into_tree()
            }
            None => {
                state.last_parent = None;
                state.repo.empty_tree()
            }
        };

        extract_file_changes(
            &commit_tree,
            &parent_tree,
            &mut state.resource_cache,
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
        backend: Backend::Gix,
        include_files,
        include_stats,
        track_renames,
        timestamp_seconds,
        parents,
        title,
        total_additions: add,
        total_deletions: del,
    }))
}

fn resolve_commit_oid(repo: &gix::Repository, spec: &str) -> Result<ObjectId, DrillError> {
    let id = repo
        .rev_parse_single(spec)
        .map_err(|e| DrillError::from_err(&format!("Invalid revision '{spec}'"), e))?;
    let commit = id
        .object()
        .map_err(|e| DrillError::from_err(&format!("Failed to load revision '{spec}'"), e))?
        .peel_to_commit()
        .map_err(|e| DrillError::from_err(&format!("Revision '{spec}' is not a commit"), e))?;
    Ok(commit.id)
}

fn collect_oids_and_repo(
    path: &str,
    from: Option<&str>,
    to: Option<&str>,
    traversal_policy: TraversalPolicy,
) -> Result<(Vec<ObjectId>, gix::ThreadSafeRepository), DrillError> {
    let repo = gix::open(path)
        .map_err(|e| DrillError::from_err("Failed to open repository with gix", e))?;

    let tip_id = match to {
        Some(to_spec) => resolve_commit_oid(&repo, to_spec)?,
        None => repo
            .head_id()
            .map_err(|e| DrillError::from_err("gix failed to resolve HEAD", e))?
            .detach(),
    };

    let walk = repo.rev_walk([tip_id]);
    let walk = match traversal_policy {
        TraversalPolicy::FullDag => walk,
        TraversalPolicy::FirstParent => walk.first_parent_only(),
    };
    let walk = if let Some(from_spec) = from {
        let from_id = resolve_commit_oid(&repo, from_spec)?;
        walk.with_hidden([from_id])
    } else {
        walk
    };

    let oids: Vec<ObjectId> = walk
        .all()
        .map_err(|e| DrillError::from_err("gix rev_walk failed", e))?
        .map(|res| {
            res.map(|info| info.id)
                .map_err(|e| DrillError::from_err("gix rev_walk step failed", e))
        })
        .collect::<Result<Vec<_>, _>>()?;

    Ok((oids, repo.into_sync()))
}

thread_local! {
    static GIX_TLS: RefCell<Option<(usize, GixWorkerState)>> = const { RefCell::new(None) };
}

fn with_worker_state<R>(
    walk_id: usize,
    sync_repo: &gix::ThreadSafeRepository,
    f: impl FnOnce(&mut GixWorkerState) -> Result<R, DrillError>,
) -> Result<R, DrillError> {
    GIX_TLS.with(|cell| {
        let mut borrow = cell.borrow_mut();
        let needs_init = match borrow.as_ref() {
            Some((id, _)) => *id != walk_id,
            None => true,
        };
        if needs_init {
            *borrow = Some((walk_id, GixWorkerState::new(sync_repo)?));
        }
        let (_, state) = borrow.as_mut().unwrap();
        state.last_parent = None;
        f(state)
    })
}

static NEXT_WALK_ID: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(1);

/// Walks commits from `HEAD` in `path` in parallel using the `gix` backend.
///
/// ```rust,no_run
/// use drill_rs::backend::gix_backend::walk_commits_gix;
/// use drill_rs::filter::StringFilter;
///
/// let commits = walk_commits_gix(".", &StringFilter::default(), false)?;
/// println!("Found {} commits", commits.len());
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_gix<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    track_renames: bool,
) -> Result<Vec<CommitBridge>, DrillError> {
    let config = WalkConfig::default()
        .with_backend(crate::backend::Backend::Gix)
        .with_track_renames(track_renames);
    walk_commits_gix_with_config(path, title_filter, &config)
}

pub fn walk_commits_gix_with_config<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    config: &WalkConfig,
) -> Result<Vec<CommitBridge>, DrillError> {
    let (oids, sync_repo) = collect_oids_and_repo(
        path,
        config.from.as_deref(),
        config.to.as_deref(),
        config.traversal_policy,
    )?;
    if oids.is_empty() {
        return Ok(Vec::new());
    }

    let repo_path = Arc::new(PathBuf::from(path));
    let walk_id = NEXT_WALK_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let threads = rayon::current_num_threads().max(1);
    let chunk_size = oids.len().div_ceil(threads * 4).clamp(32, 256);

    let chunk_results: Result<Vec<Vec<CommitBridge>>, DrillError> = oids
        .par_chunks(chunk_size)
        .map(|chunk| {
            with_worker_state(walk_id, &sync_repo, |state| {
                let mut local = Vec::new();
                for &oid in chunk {
                    if let Some(bridge) = process_commit(
                        state,
                        &repo_path,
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

/// Streams commits in batches over a bounded lock-free channel using the `gix` backend.
pub fn stream_commits_gix_with_config(
    path: &str,
    config: &WalkConfig,
) -> Result<Receiver<Result<Vec<CommitBridge>, DrillError>>, DrillError> {
    let (oids, sync_repo) = collect_oids_and_repo(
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

    let repo_path = Arc::new(PathBuf::from(path));
    let cfg = config.clone();
    let walk_id = NEXT_WALK_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let chunk_size = oids.len().div_ceil(threads * 4).clamp(32, 256);

    rayon::spawn(move || {
        let default_filter = crate::filter::StringFilter::default();
        let title_filter: &(dyn Filter + Sync) = cfg
            .filter
            .as_deref()
            .map_or(&default_filter, |f| f as &(dyn Filter + Sync));
        let _ = oids.par_chunks(chunk_size).try_for_each_with(tx, |sender, chunk| {
            let batch_res = with_worker_state(walk_id, &sync_repo, |state| {
                let mut local = Vec::new();
                for &oid in chunk {
                    if let Some(bridge) = process_commit(
                        state,
                        &repo_path,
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
    static DIFF_GIX_TLS: RefCell<Option<(PathBuf, gix::Repository, gix::diff::blob::Platform)>> =
        const { RefCell::new(None) };
}

fn with_diff_repo<R>(
    repo_path: &Path,
    f: impl FnOnce(&gix::Repository, &mut gix::diff::blob::Platform) -> Result<R, DrillError>,
) -> Result<R, DrillError> {
    DIFF_GIX_TLS.with(|cell| {
        let mut borrow = cell.borrow_mut();
        let needs_init = match borrow.as_ref() {
            Some((cached_path, _, _)) => cached_path.as_path() != repo_path,
            None => true,
        };
        if needs_init {
            let mut repo = gix::open(repo_path)
                .map_err(|e| DrillError::from_err("Failed to open repository with gix", e))?;
            repo.object_cache_size_if_unset(4 * 1024 * 1024);
            let resource_cache = repo
                .diff_resource_cache_for_tree_diff()
                .map_err(|e| DrillError::from_err("gix diff_resource_cache failed", e))?;
            *borrow = Some((repo_path.to_path_buf(), repo, resource_cache));
        }
        let (_, repo, resource_cache) = borrow.as_mut().unwrap();
        f(repo, resource_cache)
    })
}

/// Lazily diffs `commit_oid` against `target_oid` (or empty tree when `None`) using `gix`.
pub fn diff_commit(
    repo_path: &Path,
    commit_oid: &str,
    target_oid: Option<&str>,
    track_renames: bool,
    include_hunks: bool,
) -> Result<Vec<FileChange>, DrillError> {
    with_diff_repo(repo_path, |repo, resource_cache| {
        let cid = ObjectId::from_hex(commit_oid.as_bytes())
            .map_err(|e| DrillError::from_err("invalid commit oid", e))?;
        let commit_tree = repo
            .find_commit(cid)
            .map_err(|e| DrillError::from_err("gix find_commit failed", e))?
            .tree()
            .map_err(|e| DrillError::from_err("gix commit tree failed", e))?;

        let target_tree = match target_oid {
            Some(t_oid) => {
                let tid = ObjectId::from_hex(t_oid.as_bytes())
                    .map_err(|e| DrillError::from_err("invalid target oid", e))?;
                repo.find_commit(tid)
                    .map_err(|e| DrillError::from_err("gix find target commit failed", e))?
                    .tree()
                    .map_err(|e| DrillError::from_err("gix target tree failed", e))?
            }
            None => repo.empty_tree(),
        };

        let (_, files) = extract_file_changes(
            &commit_tree,
            &target_tree,
            resource_cache,
            track_renames,
            true,
            include_hunks,
        )?;
        Ok(files)
    })
}
