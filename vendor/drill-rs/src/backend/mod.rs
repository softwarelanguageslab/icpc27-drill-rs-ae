pub mod git2_backend;
pub mod gix_backend;

use std::path::Path;
use std::str::FromStr;
use std::sync::Arc;

use crossbeam_channel::Receiver;

use crate::error::DrillError;
use crate::filter::Filter;
use crate::{CommitBridge, FileChange};

/// Controls which parent edges are followed when traversing the commit DAG.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum TraversalPolicy {
    /// Follow all parent commits (full reachable DAG from tip).
    #[default]
    FullDag,
    /// Follow only the first parent at each merge commit (`git log --first-parent`).
    FirstParent,
}

impl FromStr for TraversalPolicy {
    type Err = DrillError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "full_dag" | "all" => Ok(TraversalPolicy::FullDag),
            "first_parent" | "first" => Ok(TraversalPolicy::FirstParent),
            other => Err(DrillError::new(format!(
                "Unknown traversal policy '{other}'. Expected one of: 'full_dag', 'first_parent'"
            ))),
        }
    }
}

/// Configuration for walking or streaming repository commits.
#[derive(Clone)]
pub struct WalkConfig {
    /// Backend implementation to use (defaults to `Backend::Gix`).
    pub backend: Backend,
    /// Whether to detect file renames (50% similarity threshold).
    pub track_renames: bool,
    /// Whether to diff commit trees and collect `FileChange` entries.
    pub include_files: bool,
    /// Whether to compute per-file line additions/deletions (requires `include_files`).
    pub include_stats: bool,
    /// Optional thread count override for a dedicated Rayon pool.
    pub num_threads: Option<usize>,
    /// Optional base commit OID (`from` in `from..to`, excluded from the walk).
    pub from: Option<String>,
    /// Optional tip commit OID (`to` in `from..to`, included; defaults to `HEAD` when `None`).
    pub to: Option<String>,
    /// DAG traversal policy (`FullDag` or `FirstParent`).
    pub traversal_policy: TraversalPolicy,
    /// When `true`, skip non-merge commits (`parents.len() <= 1`) before diffing or streaming.
    pub only_merges: bool,
    /// Optional commit message filter (`None` matches all commits).
    pub filter: Option<Arc<dyn Filter + Send + Sync>>,
}

impl std::fmt::Debug for WalkConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WalkConfig")
            .field("backend", &self.backend)
            .field("track_renames", &self.track_renames)
            .field("include_files", &self.include_files)
            .field("include_stats", &self.include_stats)
            .field("num_threads", &self.num_threads)
            .field("from", &self.from)
            .field("to", &self.to)
            .field("traversal_policy", &self.traversal_policy)
            .field("only_merges", &self.only_merges)
            .field("filter", &self.filter.as_ref().map(|_| "<Filter>"))
            .finish()
    }
}

impl Default for WalkConfig {
    fn default() -> Self {
        Self {
            backend: Backend::default(),
            track_renames: false,
            include_files: true,
            include_stats: true,
            num_threads: None,
            from: None,
            to: None,
            traversal_policy: TraversalPolicy::default(),
            only_merges: false,
            filter: None,
        }
    }
}

impl WalkConfig {
    /// Creates a new configuration with default settings (`Backend::Gix`, files and stats enabled).
    pub fn new() -> Self {
        Self::default()
    }

    /// Sets the git backend to use.
    pub fn with_backend(mut self, backend: Backend) -> Self {
        self.backend = backend;
        self
    }

    /// Sets whether file renames are tracked.
    pub fn with_track_renames(mut self, track_renames: bool) -> Self {
        self.track_renames = track_renames;
        self
    }

    /// Sets whether tree diffs and `FileChange` entries are collected.
    pub fn with_include_files(mut self, include_files: bool) -> Self {
        self.include_files = include_files;
        self
    }

    /// Sets whether per-file line additions and deletions are computed.
    pub fn with_include_stats(mut self, include_stats: bool) -> Self {
        self.include_stats = include_stats;
        self
    }

    /// Sets an optional Rayon thread pool size override.
    pub fn with_num_threads(mut self, num_threads: Option<usize>) -> Self {
        self.num_threads = num_threads;
        self
    }

    /// Sets the optional base commit OID (`from` in `from..to`, excluded from the walk).
    pub fn with_from(mut self, from: Option<&str>) -> Self {
        self.from = from.map(str::to_string);
        self
    }

    /// Sets the optional tip commit OID (`to` in `from..to`, included; defaults to `HEAD`).
    pub fn with_to(mut self, to: Option<&str>) -> Self {
        self.to = to.map(str::to_string);
        self
    }

    /// Sets the DAG traversal policy (`FullDag` or `FirstParent`).
    pub fn with_traversal_policy(mut self, traversal_policy: TraversalPolicy) -> Self {
        self.traversal_policy = traversal_policy;
        self
    }

    /// Sets whether to skip non-merge commits (`parents.len() <= 1`) before diffing or streaming.
    pub fn with_only_merges(mut self, only_merges: bool) -> Self {
        self.only_merges = only_merges;
        self
    }

    /// Sets an optional commit message filter (`None` by default, matching all commits).
    pub fn with_filter<F: Filter + Send + Sync + 'static>(mut self, filter: F) -> Self {
        self.filter = Some(Arc::new(filter));
        self
    }

    fn build_consumer_pool(&self) -> Result<rayon::ThreadPool, DrillError> {
        let consumer_threads = self
            .num_threads
            .unwrap_or_else(|| (rayon::current_num_threads() / 2).max(1));
        rayon::ThreadPoolBuilder::new()
            .num_threads(consumer_threads)
            .build()
            .map_err(|e| DrillError::from_err("Failed to build consumer thread pool", e))
    }

    /// Streams commits for `path` and invokes `f` in parallel for each commit using an internal
    /// consumer Rayon pool (isolated from the stream producer pool).
    pub fn par_for_each<F>(&self, path: &str, f: F) -> Result<(), DrillError>
    where
        F: Fn(&CommitBridge) + Send + Sync,
    {
        let rx = stream_commits_with_config(path, self)?;
        let pool = self.build_consumer_pool()?;
        let cancelled = std::sync::atomic::AtomicBool::new(false);

        let worker_results: Vec<Result<(), DrillError>> = pool.broadcast(|_| {
            while !cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                let Ok(batch_res) = rx.recv() else {
                    break;
                };
                match batch_res {
                    Ok(batch) => {
                        for commit in &batch {
                            if cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                                break;
                            }
                            f(commit);
                        }
                    }
                    Err(err) => {
                        cancelled.store(true, std::sync::atomic::Ordering::Relaxed);
                        return Err(err);
                    }
                }
            }
            Ok(())
        });

        for res in worker_results {
            res?;
        }
        Ok(())
    }

    /// Streams commits for `path`, maps each commit in parallel with `f` using an internal
    /// consumer Rayon pool, and collects all results.
    pub fn par_map<R, F>(&self, path: &str, f: F) -> Result<Vec<R>, DrillError>
    where
        R: Send,
        F: Fn(&CommitBridge) -> R + Send + Sync,
    {
        let rx = stream_commits_with_config(path, self)?;
        let pool = self.build_consumer_pool()?;
        let cancelled = std::sync::atomic::AtomicBool::new(false);

        let worker_results: Vec<Result<Vec<R>, DrillError>> = pool.broadcast(|_| {
            let mut local = Vec::new();
            while !cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                let Ok(batch_res) = rx.recv() else {
                    break;
                };
                match batch_res {
                    Ok(batch) => {
                        local.reserve(batch.len());
                        for commit in &batch {
                            if cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                                break;
                            }
                            local.push(f(commit));
                        }
                    }
                    Err(err) => {
                        cancelled.store(true, std::sync::atomic::Ordering::Relaxed);
                        return Err(err);
                    }
                }
            }
            Ok(local)
        });

        let mut out = Vec::new();
        for res in worker_results {
            out.extend(res?);
        }
        Ok(out)
    }

    /// Streams commits for `path`, maps each owned commit in parallel with fallible `f` using an
    /// internal consumer Rayon pool, keeps `Some(v)` results, and short-circuits on the first error.
    pub fn par_try_map<R, E, F>(&self, path: &str, f: F) -> Result<Result<Vec<R>, E>, DrillError>
    where
        R: Send,
        E: Send,
        F: Fn(CommitBridge) -> Result<Option<R>, E> + Send + Sync,
    {
        let rx = stream_commits_with_config(path, self)?;
        let pool = self.build_consumer_pool()?;
        let cancelled = std::sync::atomic::AtomicBool::new(false);

        let worker_results: Vec<Result<Result<Vec<R>, E>, DrillError>> = pool.broadcast(|_| {
            let mut local = Vec::new();
            while !cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                let Ok(batch_res) = rx.recv() else {
                    break;
                };
                match batch_res {
                    Ok(batch) => {
                        for commit in batch {
                            if cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                                break;
                            }
                            match f(commit) {
                                Ok(Some(val)) => local.push(val),
                                Ok(None) => {}
                                Err(err) => {
                                    cancelled.store(true, std::sync::atomic::Ordering::Relaxed);
                                    return Ok(Err(err));
                                }
                            }
                        }
                    }
                    Err(err) => {
                        cancelled.store(true, std::sync::atomic::Ordering::Relaxed);
                        return Err(err);
                    }
                }
            }
            Ok(Ok(local))
        });

        let mut out = Vec::new();
        for res in worker_results {
            match res? {
                Ok(items) => out.extend(items),
                Err(err) => return Ok(Err(err)),
            }
        }
        Ok(Ok(out))
    }
}

/// Trait implemented by zero-sized backend marker types to walk repository commits.
pub trait CommitBackend {
    /// Walks commits from `HEAD` in `path`, keeping those matching `title_filter`.
    fn walk_commits<F: Filter + ?Sized>(
        path: &str,
        title_filter: &F,
        track_renames: bool,
    ) -> Result<Vec<CommitBridge>, DrillError>;
}

/// Zero-sized marker type for the `git2` Rayon `map_init` backend.
#[derive(Debug, Clone, Copy, Default)]
pub struct Git2;

/// Zero-sized marker type for the `gix` (gitoxide) backend.
#[derive(Debug, Clone, Copy, Default)]
pub struct Gix;

impl CommitBackend for Git2 {
    fn walk_commits<F: Filter + ?Sized>(
        path: &str,
        title_filter: &F,
        track_renames: bool,
    ) -> Result<Vec<CommitBridge>, DrillError> {
        git2_backend::walk_commits_map_init(path, title_filter, track_renames)
    }
}

impl CommitBackend for Gix {
    fn walk_commits<F: Filter + ?Sized>(
        path: &str,
        title_filter: &F,
        track_renames: bool,
    ) -> Result<Vec<CommitBridge>, DrillError> {
        gix_backend::walk_commits_gix(path, title_filter, track_renames)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Backend {
    Git2,
    #[default]
    Gix,
}

impl Backend {
    /// Returns the string identifier for this backend.
    ///
    /// ```
    /// use drill_rs::backend::Backend;
    ///
    /// assert_eq!(Backend::Gix.as_str(), "gix");
    /// ```
    pub fn as_str(&self) -> &'static str {
        match self {
            Backend::Git2 => "git2",
            Backend::Gix => "gix",
        }
    }
}

impl FromStr for Backend {
    type Err = DrillError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "git2" => Ok(Backend::Git2),
            "gix" => Ok(Backend::Gix),
            other => Err(DrillError::new(format!(
                "Unknown backend '{other}'. Expected one of: 'git2', 'gix'"
            ))),
        }
    }
}

/// Walks commits from `HEAD` in `path` using the selected `backend`.
///
/// ```rust,no_run
/// use drill_rs::backend::{Backend, walk_commits_with_backend};
/// use drill_rs::filter::StringFilter;
///
/// let commits = walk_commits_with_backend(".", &StringFilter::default(), Backend::Gix, false)?;
/// println!("Found {} commits", commits.len());
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_with_backend<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    backend: Backend,
    track_renames: bool,
) -> Result<Vec<CommitBridge>, DrillError> {
    let config = WalkConfig::default()
        .with_backend(backend)
        .with_track_renames(track_renames);
    walk_commits_with_config(path, title_filter, &config)
}

/// Walks commits from `HEAD` in `path` using the provided [`WalkConfig`].
///
/// When `config.include_files` is `false`, tree and blob loading are skipped entirely (commit metadata only).
/// When `config.include_files` is `true` and `config.include_stats` is `false`, tree diffs are performed
/// to collect modified file paths without loading or diffing file blobs for line additions/deletions.
///
/// ```rust,no_run
/// use drill_rs::backend::{Backend, WalkConfig, walk_commits_with_config};
/// use drill_rs::filter::StringFilter;
///
/// let config = WalkConfig::new().with_backend(Backend::Gix).with_include_stats(false);
/// let commits = walk_commits_with_config(".", &StringFilter::default(), &config)?;
/// println!("Found {} commits", commits.len());
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_with_config<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    config: &WalkConfig,
) -> Result<Vec<CommitBridge>, DrillError> {
    let run = || match config.backend {
        Backend::Git2 => git2_backend::walk_commits_map_init_with_config(path, title_filter, config),
        Backend::Gix => gix_backend::walk_commits_gix_with_config(path, title_filter, config),
    };

    match config.num_threads {
        Some(n) => {
            let pool = rayon::ThreadPoolBuilder::new()
                .num_threads(n)
                .build()
                .map_err(|e| DrillError::from_err("Failed to build thread pool", e))?;
            pool.install(run)
        }
        None => run(),
    }
}

/// Streams commits from `HEAD` in `path` in parallel batches over a bounded lock-free channel
/// using the provided [`WalkConfig`].
pub fn stream_commits_with_config(
    path: &str,
    config: &WalkConfig,
) -> Result<Receiver<Result<Vec<CommitBridge>, DrillError>>, DrillError> {
    match config.backend {
        Backend::Git2 => git2_backend::stream_commits_git2_with_config(path, config),
        Backend::Gix => gix_backend::stream_commits_gix_with_config(path, config),
    }
}

/// Walks commits using a dedicated Rayon thread pool when `num_threads` is `Some`.
///
/// ```rust,no_run
/// use drill_rs::backend::{Backend, walk_commits_with_threads};
/// use drill_rs::filter::StringFilter;
///
/// let commits = walk_commits_with_threads(".", &StringFilter::default(), Backend::Git2, Some(4), false)?;
/// println!("Found {} commits", commits.len());
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_with_threads<F: Filter + ?Sized>(
    path: &str,
    title_filter: &F,
    backend: Backend,
    num_threads: Option<usize>,
    track_renames: bool,
) -> Result<Vec<CommitBridge>, DrillError> {
    let config = WalkConfig::default()
        .with_backend(backend)
        .with_num_threads(num_threads)
        .with_track_renames(track_renames);
    walk_commits_with_config(path, title_filter, &config)
}

/// Lazily diffs `commit_oid` against `target_oid` (or empty tree when `None`).
pub fn diff_commit(
    repo_path: &Path,
    commit_oid: &str,
    target_oid: Option<&str>,
    backend: Backend,
    track_renames: bool,
    include_hunks: bool,
) -> Result<Vec<FileChange>, DrillError> {
    match backend {
        Backend::Git2 => {
            git2_backend::diff_commit(repo_path, commit_oid, target_oid, track_renames, include_hunks)
        }
        Backend::Gix => {
            gix_backend::diff_commit(repo_path, commit_oid, target_oid, track_renames, include_hunks)
        }
    }
}
