pub mod backend;
pub mod error;
pub mod filter;

use std::collections::{HashSet, VecDeque};
use std::path::PathBuf;
use std::str::FromStr;
use std::sync::Arc;

use backend::Backend;
pub use backend::{
    CommitBackend, Git2, Gix, TraversalPolicy, WalkConfig, stream_commits_with_config,
    walk_commits_with_backend, walk_commits_with_config,
};
use crossbeam_channel::Receiver;
use error::DrillError;
use filter::{Filter, PyFieldRule, PyFilter, PyRuleFilter, StringFilter};
use pyo3::prelude::*;

/// A contiguous unified-diff hunk within a `FileChange`.
#[derive(Clone, Debug, PartialEq, Eq)]
#[pyclass]
pub struct Hunk {
    /// 1-based starting line number in the old file.
    #[pyo3(get)]
    pub old_start: u32,
    /// Number of lines from the old file covered by this hunk.
    #[pyo3(get)]
    pub old_lines: u32,
    /// 1-based starting line number in the new file.
    #[pyo3(get)]
    pub new_start: u32,
    /// Number of lines in the new file covered by this hunk.
    #[pyo3(get)]
    pub new_lines: u32,
    /// Unified diff hunk header (e.g., `@@ -1,4 +1,5 @@`).
    #[pyo3(get)]
    pub header: String,
    /// Diff lines prefixed with `+`, `-`, or a leading space for context.
    #[pyo3(get)]
    pub lines: Vec<String>,
}

/// Per-file diff entry for a commit.
#[derive(Clone, Debug, PartialEq, Eq)]
#[pyclass]
pub struct FileChange {
    /// Path of the changed file (new path on renames).
    #[pyo3(get)]
    pub filename: PathBuf,
    /// Previous path if `track_renames=True` and the file was renamed; otherwise `None`.
    #[pyo3(get)]
    pub old_filename: Option<PathBuf>,
    /// Number of added lines in this file.
    #[pyo3(get)]
    pub additions: usize,
    /// Number of deleted lines in this file.
    #[pyo3(get)]
    pub deletions: usize,
    /// Unified diff hunks when requested via `diff(include_hunks=True)` or evil-merge inspection; otherwise `None`.
    #[pyo3(get)]
    pub hunks: Option<Vec<Hunk>>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MergeType {
    TwoParent,
    Octopus,
}

impl<'py> IntoPyObject<'py> for MergeType {
    type Target = pyo3::types::PyString;
    type Output = Bound<'py, Self::Target>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let s = match self {
            MergeType::TwoParent => "two_parent",
            MergeType::Octopus => "octopus",
        };
        Ok(pyo3::types::PyString::new(py, s))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum MergeHandling {
    Skip,
    #[default]
    FirstParent,
    Net,
}

impl FromStr for MergeHandling {
    type Err = DrillError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "skip" => Ok(MergeHandling::Skip),
            "first_parent" | "first" => Ok(MergeHandling::FirstParent),
            "net" => Ok(MergeHandling::Net),
            other => Err(DrillError::new(format!(
                "Unknown merge handling '{other}'. Expected one of: 'skip', 'first_parent', 'net'"
            ))),
        }
    }
}

/// Aggregated line and file churn statistics for a commit.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[pyclass]
pub struct ChurnStat {
    /// Total lines added.
    #[pyo3(get)]
    pub additions: usize,
    /// Total lines deleted.
    #[pyo3(get)]
    pub deletions: usize,
    /// Number of files changed.
    #[pyo3(get)]
    pub files_changed: usize,
}

/// Read-only representation of a Git commit and lazy/cached diff helpers.
#[pyclass]
#[derive(Clone, Debug)]
pub struct CommitBridge {
    /// Full commit message.
    #[pyo3(get)]
    pub title: String,
    /// Full 40-character hexadecimal commit SHA-1 OID.
    #[pyo3(get)]
    pub oid: String,
    pub(crate) files_changes: Vec<FileChange>,
    pub(crate) repo_path: Arc<PathBuf>,
    pub(crate) backend: Backend,
    pub(crate) include_files: bool,
    pub(crate) include_stats: bool,
    pub(crate) track_renames: bool,
    pub(crate) total_additions: usize,
    pub(crate) total_deletions: usize,
    /// Commit timestamp in Unix epoch seconds.
    #[pyo3(get)]
    pub timestamp_seconds: i64,
    /// List of parent commit OIDs (empty for root commits, length > 1 for merges).
    #[pyo3(get)]
    pub parents: Vec<String>,
}

impl PartialEq for CommitBridge {
    fn eq(&self, other: &Self) -> bool {
        self.title == other.title
            && self.oid == other.oid
            && self.files_changes == other.files_changes
            && self.total_additions == other.total_additions
            && self.total_deletions == other.total_deletions
            && self.timestamp_seconds == other.timestamp_seconds
            && self.parents == other.parents
    }
}

impl Eq for CommitBridge {}

impl CommitBridge {
    /// Returns the abbreviated 7-character commit OID prefix (or full OID if shorter).
    pub fn short_oid(&self) -> &str {
        &self.oid[..7.min(self.oid.len())]
    }

    /// Diffs this commit against `"parent"` (first parent), `None` (empty tree), or an explicit commit OID.
    pub fn diff_with(
        &self,
        target: Option<&str>,
        include_hunks: bool,
        track_renames: Option<bool>,
    ) -> Result<Vec<FileChange>, DrillError> {
        let renames = track_renames.unwrap_or(self.track_renames);
        let can_use_cached = !include_hunks
            && self.include_files
            && self.include_stats
            && renames == self.track_renames;

        match target {
            Some("parent") => {
                if self.parents.is_empty() {
                    return Err(DrillError::new(format!(
                        "Commit {} has no parent",
                        self.oid
                    )));
                }
                if can_use_cached {
                    return Ok(self.files_changes.clone());
                }
                backend::diff_commit(
                    &self.repo_path,
                    &self.oid,
                    Some(&self.parents[0]),
                    self.backend,
                    renames,
                    include_hunks,
                )
            }
            None => {
                if can_use_cached && self.parents.is_empty() {
                    return Ok(self.files_changes.clone());
                }
                backend::diff_commit(
                    &self.repo_path,
                    &self.oid,
                    None,
                    self.backend,
                    renames,
                    include_hunks,
                )
            }
            Some(other_oid) => backend::diff_commit(
                &self.repo_path,
                &self.oid,
                Some(other_oid),
                self.backend,
                renames,
                include_hunks,
            ),
        }
    }

    fn changed_lines_against(
        &self,
        parent_oid: &str,
    ) -> Result<HashSet<(PathBuf, String)>, DrillError> {
        let files = self.diff_with(Some(parent_oid), true, Some(false))?;
        let mut changed = HashSet::new();
        for fc in files {
            if let Some(hunks) = fc.hunks {
                for hunk in hunks {
                    for line in hunk.lines {
                        if line.starts_with('+') || line.starts_with('-') {
                            changed.insert((fc.filename.clone(), line));
                        }
                    }
                }
            }
        }
        Ok(changed)
    }

    /// Computes the `(filename, line)` changes present against `parents[0]` and retained across
    /// all remaining parents, returning `(p0_files, common)` or `None` if not an evil merge.
    fn evil_common_changes(
        &self,
    ) -> Result<Option<(Vec<FileChange>, HashSet<(PathBuf, String)>)>, DrillError> {
        if self.parents.len() <= 1 {
            return Ok(None);
        }

        let p0_files = self.diff_with(Some(&self.parents[0]), true, Some(false))?;
        let mut common = HashSet::new();
        for fc in &p0_files {
            if let Some(hunks) = &fc.hunks {
                for hunk in hunks {
                    for line in &hunk.lines {
                        if line.starts_with('+') || line.starts_with('-') {
                            common.insert((fc.filename.clone(), line.clone()));
                        }
                    }
                }
            }
        }
        if common.is_empty() {
            return Ok(None);
        }

        for parent_oid in &self.parents[1..] {
            let next = self.changed_lines_against(parent_oid)?;
            common.retain(|item| next.contains(item));
            if common.is_empty() {
                return Ok(None);
            }
        }

        Ok(Some((p0_files, common)))
    }

    /// Returns the `FileChange`s and `Hunk`s introduced by an evil merge (absent from all parents),
    /// or `None` if this commit is not an evil merge.
    pub fn evil_merge_diff(&self) -> Result<Option<Vec<FileChange>>, DrillError> {
        let Some((p0_files, common)) = self.evil_common_changes()? else {
            return Ok(None);
        };

        let mut evil_files = Vec::new();
        for fc in p0_files {
            let Some(hunks) = fc.hunks else {
                continue;
            };
            let mut evil_hunks = Vec::new();
            let mut file_adds = 0usize;
            let mut file_dels = 0usize;

            for hunk in hunks {
                let has_evil = hunk.lines.iter().any(|line| {
                    (line.starts_with('+') || line.starts_with('-'))
                        && common.contains(&(fc.filename.clone(), line.clone()))
                });
                if !has_evil {
                    continue;
                }

                let mut filtered_lines = Vec::new();
                for line in hunk.lines {
                    if line.starts_with('+') {
                        if common.contains(&(fc.filename.clone(), line.clone())) {
                            file_adds += 1;
                            filtered_lines.push(line);
                        }
                    } else if line.starts_with('-') {
                        if common.contains(&(fc.filename.clone(), line.clone())) {
                            file_dels += 1;
                            filtered_lines.push(line);
                        }
                    } else {
                        filtered_lines.push(line);
                    }
                }

                evil_hunks.push(Hunk {
                    old_start: hunk.old_start,
                    old_lines: hunk.old_lines,
                    new_start: hunk.new_start,
                    new_lines: hunk.new_lines,
                    header: hunk.header,
                    lines: filtered_lines,
                });
            }

            if !evil_hunks.is_empty() {
                evil_files.push(FileChange {
                    filename: fc.filename,
                    old_filename: fc.old_filename,
                    additions: file_adds,
                    deletions: file_dels,
                    hunks: Some(evil_hunks),
                });
            }
        }

        if evil_files.is_empty() {
            Ok(None)
        } else {
            Ok(Some(evil_files))
        }
    }

    /// Returns `true` if this commit is a merge that introduces `+/-` line changes
    /// present in the diff against *every* parent.
    pub fn check_evil_merge(&self) -> Result<bool, DrillError> {
        Ok(self.evil_common_changes()?.is_some())
    }

    /// Computes churn (`additions`, `deletions`, `files_changed`) under the requested merge-handling policy.
    pub fn churn_with(&self, on_merge: MergeHandling) -> Result<ChurnStat, DrillError> {
        let base = ChurnStat {
            additions: self.total_additions,
            deletions: self.total_deletions,
            files_changed: self.files_changes.len(),
        };
        if self.parents.len() <= 1 {
            return Ok(base);
        }
        match on_merge {
            MergeHandling::FirstParent => Ok(base),
            MergeHandling::Skip => Ok(ChurnStat {
                additions: 0,
                deletions: 0,
                files_changed: 0,
            }),
            MergeHandling::Net => match self.evil_merge_diff()? {
                Some(files) => {
                    let mut additions = 0usize;
                    let mut deletions = 0usize;
                    for fc in &files {
                        additions += fc.additions;
                        deletions += fc.deletions;
                    }
                    Ok(ChurnStat {
                        additions,
                        deletions,
                        files_changed: files.len(),
                    })
                }
                None => Ok(ChurnStat {
                    additions: 0,
                    deletions: 0,
                    files_changed: 0,
                }),
            },
        }
    }
}

#[pymethods]
impl CommitBridge {
    /// Returns the number of modified files in $O(1)$ without cloning `files_changes` into Python.
    #[getter]
    pub fn num_files_changed(&self) -> usize {
        self.files_changes.len()
    }

    /// Returns the number of parent commits in $O(1)$ without cloning `parents` into Python.
    #[getter]
    pub fn num_parents(&self) -> usize {
        self.parents.len()
    }

    /// Returns `True` if the commit has more than one parent (a merge commit).
    #[getter]
    pub fn is_merge(&self) -> bool {
        self.parents.len() > 1
    }

    /// Returns `"two_parent"` or `"octopus"` for merge commits, or `None` for non-merge commits.
    #[getter]
    pub fn merge_type(&self) -> Option<MergeType> {
        match self.parents.len() {
            0 | 1 => None,
            2 => Some(MergeType::TwoParent),
            _ => Some(MergeType::Octopus),
        }
    }

    /// Diffs this commit against `"parent"` (first parent), `None` (empty tree), or an explicit OID.
    #[pyo3(signature = (target = Some("parent"), include_hunks = false, track_renames = None))]
    pub fn diff(
        &self,
        py: Python<'_>,
        target: Option<&str>,
        include_hunks: bool,
        track_renames: Option<bool>,
    ) -> PyResult<Vec<FileChange>> {
        py.allow_threads(|| self.diff_with(target, include_hunks, track_renames))
            .map_err(PyErr::from)
    }

    /// Returns the `FileChange`s and `Hunk`s introduced by an evil merge, or `None` otherwise.
    pub fn get_evil_merge_diff(&self, py: Python<'_>) -> PyResult<Option<Vec<FileChange>>> {
        if !self.is_merge() {
            return Ok(None);
        }
        py.allow_threads(|| self.evil_merge_diff())
            .map_err(PyErr::from)
    }

    /// Returns `True` if this merge commit introduces line changes absent from all parents.
    #[getter]
    pub fn is_evil_merge(&self, py: Python<'_>) -> PyResult<bool> {
        if !self.is_merge() {
            return PyResult::Ok(false);
        } // there is no need to compute further if the commit is not a merge

        py.allow_threads(|| self.check_evil_merge())
            .map_err(PyErr::from)
    }

    /// Computes churn (`additions`, `deletions`, `files_changed`) for this commit.
    ///
    /// `on_merge`: `"first_parent"` (default), `"skip"`, or `"net"` (evil-merge-only changes).
    #[pyo3(signature = (on_merge = "first_parent"))]
    pub fn churn(&self, py: Python<'_>, on_merge: &str) -> PyResult<ChurnStat> {
        let mode = MergeHandling::from_str(on_merge)
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
        py.allow_threads(|| self.churn_with(mode))
            .map_err(PyErr::from)
    }
}

/// Low-contention batched streaming iterator yielding `CommitBridge` items from background workers.
#[pyclass]
pub struct CommitStream {
    rx: Option<Receiver<Result<Vec<CommitBridge>, DrillError>>>,
    local_buf: VecDeque<CommitBridge>,
}

#[pymethods]
impl CommitStream {
    /// Returns `self` as an iterator.
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    /// Yields the next `CommitBridge`, or raises `StopIteration` when exhausted.
    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<CommitBridge>> {
        if let Some(item) = self.local_buf.pop_front() {
            return Ok(Some(item));
        }

        let Some(rx) = &self.rx else {
            return Ok(None);
        };

        loop {
            let next_batch = py.allow_threads(|| rx.recv());
            match next_batch {
                Ok(Ok(batch)) => {
                    if batch.is_empty() {
                        continue;
                    }
                    self.local_buf.extend(batch);
                    return Ok(self.local_buf.pop_front());
                }
                Ok(Err(err)) => {
                    self.rx = None;
                    return Err(PyErr::from(err));
                }
                Err(_) => {
                    self.rx = None;
                    return Ok(None);
                }
            }
        }
    }
}

pub struct AnalysisConfig {
    pub drill_files: bool,
    pub compute_line_stats: bool,
    pub filter_on_msg: bool, //
    pub filter_on_description: bool,
}

impl Default for AnalysisConfig {
    fn default() -> Self {
        Self {
            drill_files: true,
            compute_line_stats: true,
            filter_on_msg: true,
            filter_on_description: true,
        }
    }
}

/// Walks commits from `HEAD` in `path` using backend `B` without rename tracking.
///
/// ```rust,no_run
/// use drill_rs::{Git2, filter::StringFilter, walk_commits_impl};
///
/// let filter = StringFilter::new(false, vec!["fix".into()]);
/// let commits = walk_commits_impl::<Git2>(".", &filter)?;
/// use drill_rs::backend::MergeHandling;
/// for c in commits {
///     let stat = c.churn_with(MergeHandling::FirstParent)?;
///     println!("{}: {} (+{}/-{})", c.oid, c.title, stat.additions, stat.deletions);
/// }
/// # Ok::<(), drill_rs::error::DrillError>(())
/// ```
pub fn walk_commits_impl<B: CommitBackend>(
    path: &str,
    title_filter: &(dyn Filter + Sync),
) -> Result<Vec<CommitBridge>, DrillError> {
    B::walk_commits(path, title_filter, false)
}

/// Walks commits in the repository at `path` in parallel and collects matching `CommitBridge`s.
///
/// - `title_filter`: Optional `StringFilter` or `RuleFilter` applied to commit messages (`None` matches all).
/// - `backend`: Git backend to use: `"gix"` (default) or `"git2"`.
/// - `track_renames`: Detect file renames (50% similarity threshold, no copy detection).
/// - `include_files`: Collect per-file diff entries. Set to `False` for commit metadata only.
/// - `include_stats`: Compute per-file line additions and deletions (requires `include_files=True`).
/// - `from_oid`: Optional exclusive base commit OID (`from_oid..to_oid` range).
/// - `to_oid`: Optional inclusive tip commit OID (defaults to `HEAD` when `None`).
/// - `traversal_policy`: Parent traversal policy: `"full_dag"` (default) or `"first_parent"`.
///
/// Raises `RuntimeError` if the repository cannot be opened, OIDs are invalid, or traversal fails.
///
/// ```python
/// from drill_rs import StringFilter, walk_commits
///
/// commits = walk_commits(".", title_filter=StringFilter(keywords=["fix"]), backend="git2")
/// for c in commits:
///     stat = c.churn()
///     print(c.oid, c.title, f"+{stat.additions}/-{stat.deletions}")
/// ```
#[pyfunction]
#[pyo3(signature = (
    path,
    title_filter = None,
    backend = "gix",
    track_renames = false,
    include_files = true,
    include_stats = true,
    from_oid = None,
    to_oid = None,
    traversal_policy = "full_dag",
))]
#[allow(clippy::too_many_arguments)]
pub fn walk_commits(
    py: Python<'_>,
    path: String,
    title_filter: Option<PyFilter>,
    backend: &str,
    track_renames: bool,
    include_files: bool,
    include_stats: bool,
    from_oid: Option<&str>,
    to_oid: Option<&str>,
    traversal_policy: &str,
) -> PyResult<Vec<CommitBridge>> {
    let filter = title_filter.unwrap_or_default();
    let config = WalkConfig::default()
        .with_backend(Backend::from_str(backend).map_err(PyErr::from)?)
        .with_track_renames(track_renames)
        .with_include_files(include_files)
        .with_include_stats(include_stats)
        .with_from(from_oid)
        .with_to(to_oid)
        .with_traversal_policy(TraversalPolicy::from_str(traversal_policy).map_err(PyErr::from)?);
    py.allow_threads(|| backend::walk_commits_with_config(&path, &filter, &config))
        .map_err(PyErr::from)
}

/// Streams commits from the repository at `path` in parallel batches,
/// yielding `CommitBridge` objects as an iterator without eager full-history collection.
///
/// - `title_filter`: Optional `StringFilter` or `RuleFilter` applied to commit messages (`None` matches all).
/// - `backend`: Git backend to use: `"gix"` (default) or `"git2"`.
/// - `track_renames`: Detect file renames (50% similarity threshold, no copy detection).
/// - `include_files`: Collect per-file diff entries. Set to `False` for commit metadata only.
/// - `include_stats`: Compute per-file line additions and deletions (requires `include_files=True`).
/// - `from_oid`: Optional exclusive base commit OID (`from_oid..to_oid` range).
/// - `to_oid`: Optional inclusive tip commit OID (defaults to `HEAD` when `None`).
/// - `traversal_policy`: Parent traversal policy: `"full_dag"` (default) or `"first_parent"`.
///
/// Raises `RuntimeError` if the repository cannot be opened or OIDs are invalid.
#[pyfunction]
#[pyo3(signature = (
    path,
    title_filter = None,
    backend = "gix",
    track_renames = false,
    include_files = true,
    include_stats = true,
    from_oid = None,
    to_oid = None,
    traversal_policy = "full_dag",
))]
#[allow(clippy::too_many_arguments)]
pub fn iter_commits(
    py: Python<'_>,
    path: String,
    title_filter: Option<PyFilter>,
    backend: &str,
    track_renames: bool,
    include_files: bool,
    include_stats: bool,
    from_oid: Option<&str>,
    to_oid: Option<&str>,
    traversal_policy: &str,
) -> PyResult<CommitStream> {
    let mut config = WalkConfig::default()
        .with_backend(Backend::from_str(backend).map_err(PyErr::from)?)
        .with_track_renames(track_renames)
        .with_include_files(include_files)
        .with_include_stats(include_stats)
        .with_from(from_oid)
        .with_to(to_oid)
        .with_traversal_policy(TraversalPolicy::from_str(traversal_policy).map_err(PyErr::from)?);
    if let Some(filter) = title_filter {
        config = config.with_filter(filter);
    }
    let rx = py
        .allow_threads(|| backend::stream_commits_with_config(&path, &config))
        .map_err(PyErr::from)?;
    Ok(CommitStream {
        rx: Some(rx),
        local_buf: VecDeque::new(),
    })
}

/// Streams commits from `HEAD` in the repository at `path` and maps a Python callable `func`
/// over each `CommitBridge` in parallel using an internal Rayon consumer pool.
///
/// - When `func` invokes GIL-releasing `CommitBridge` methods (such as `is_evil_merge`,
///   `get_evil_merge_diff()`, `churn(on_merge="net")`, or `diff()`), multiple worker threads
///   execute git/diff work concurrently while reusing per-thread repository caches.
/// - Set `only_merges=True` to filter out non-merge commits in Rust before diffing or acquiring
///   the GIL.
/// - Set `skip_none=True` to drop `None` return values immediately instead of collecting them.
/// - Set `num_threads` to override the consumer pool size (defaults to half of available Rayon
///   threads to avoid oversubscription with the stream producer).
/// - Results are returned in unordered parallel completion order; return compact summaries rather
///   than full `FileChange`/`Hunk` lists on very large repositories.
#[pyfunction]
#[pyo3(signature = (
    path,
    func,
    title_filter = None,
    backend = "gix",
    track_renames = false,
    include_files = true,
    include_stats = true,
    from_oid = None,
    to_oid = None,
    traversal_policy = "full_dag",
    only_merges = false,
    skip_none = false,
    num_threads = None,
))]
#[allow(clippy::too_many_arguments)]
pub fn par_map(
    py: Python<'_>,
    path: String,
    func: Bound<'_, PyAny>,
    title_filter: Option<PyFilter>,
    backend: &str,
    track_renames: bool,
    include_files: bool,
    include_stats: bool,
    from_oid: Option<&str>,
    to_oid: Option<&str>,
    traversal_policy: &str,
    only_merges: bool,
    skip_none: bool,
    num_threads: Option<usize>,
) -> PyResult<Vec<Py<PyAny>>> {
    if !func.is_callable() {
        return Err(pyo3::exceptions::PyTypeError::new_err(
            "par_map() argument 'func' must be callable",
        ));
    }
    let func = func.unbind();

    let mut config = WalkConfig::default()
        .with_backend(Backend::from_str(backend).map_err(PyErr::from)?)
        .with_track_renames(track_renames)
        .with_include_files(include_files)
        .with_include_stats(include_stats)
        .with_from(from_oid)
        .with_to(to_oid)
        .with_traversal_policy(TraversalPolicy::from_str(traversal_policy).map_err(PyErr::from)?)
        .with_only_merges(only_merges)
        .with_num_threads(num_threads);
    if let Some(filter) = title_filter {
        config = config.with_filter(filter);
    }

    let res = py.allow_threads(|| {
        config.par_try_map(&path, |commit| {
            Python::with_gil(|py| {
                let py_commit = Py::new(py, commit)?;
                let val = func.call1(py, (py_commit,))?;
                if skip_none && val.is_none(py) {
                    Ok(None)
                } else {
                    Ok(Some(val))
                }
            })
        })
    });

    match res {
        Ok(Ok(items)) => Ok(items),
        Ok(Err(py_err)) => Err(py_err),
        Err(drill_err) => Err(PyErr::from(drill_err)),
    }
}

/// Fast Git history mining and diff analysis in Rust for Python.
///
/// Provides eager (`walk_commits`), streaming (`iter_commits`), and parallel
/// callback (`par_map`) commit traversal over `gix` and `git2` backends, with
/// keyword (`StringFilter`) and regex-rule (`RuleFilter`) filtering, rename
/// tracking, and evil-merge / churn analysis on `CommitBridge`.
#[pymodule]
fn drill_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(walk_commits, m)?)?;
    m.add_function(wrap_pyfunction!(iter_commits, m)?)?;
    m.add_function(wrap_pyfunction!(par_map, m)?)?;
    m.add_class::<CommitBridge>()?;
    m.add_class::<ChurnStat>()?;
    m.add_class::<CommitStream>()?;
    m.add_class::<Hunk>()?;
    m.add_class::<FileChange>()?;
    m.add_class::<StringFilter>()?;
    m.add("Filter", m.getattr("StringFilter")?)?;
    m.add_class::<PyFieldRule>()?;
    m.add_class::<PyRuleFilter>()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;
    use std::fs;
    use std::path::{Path, PathBuf};

    use git2::Repository;

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(name: &str) -> Self {
            let path =
                std::env::temp_dir().join(format!("drill_rs_test_{}_{}", name, std::process::id()));
            let _ = fs::remove_dir_all(&path);
            fs::create_dir_all(&path).expect("create temp dir");
            Self(path)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn commit_changes(
        repo: &Repository,
        writes: &[(&str, &[u8])],
        deletes: &[&str],
        message: &str,
        timestamp: i64,
    ) -> git2::Oid {
        let workdir = repo.workdir().unwrap();
        let mut index = repo.index().unwrap();

        for (rel, content) in writes {
            let full = workdir.join(rel);
            if let Some(parent) = full.parent() {
                fs::create_dir_all(parent).unwrap();
            }
            fs::write(&full, content).unwrap();
            index.add_path(Path::new(rel)).unwrap();
        }

        for rel in deletes {
            let full = workdir.join(rel);
            if full.exists() {
                fs::remove_file(&full).unwrap();
            }
            index.remove_path(Path::new(rel)).unwrap();
        }

        index.write().unwrap();
        let tree_id = index.write_tree().unwrap();
        let tree = repo.find_tree(tree_id).unwrap();
        let sig = git2::Signature::new("Test", "test@example.com", &git2::Time::new(timestamp, 0))
            .unwrap();

        let parents = match repo.head() {
            Ok(head) => vec![head.peel_to_commit().unwrap()],
            Err(_) => vec![],
        };
        let parent_refs: Vec<&git2::Commit> = parents.iter().collect();

        repo.commit(Some("HEAD"), &sig, &sig, message, &tree, &parent_refs)
            .unwrap()
    }

    fn normalize(mut commits: Vec<CommitBridge>) -> BTreeMap<String, CommitBridge> {
        let mut map = BTreeMap::new();
        for c in &mut commits {
            c.files_changes.sort_by(|a, b| a.filename.cmp(&b.filename));
        }
        for c in commits {
            map.insert(c.oid.clone(), c);
        }
        map
    }

    fn assert_all_backends_match_with_renames<F: Filter + ?Sized>(
        repo_path: &str,
        filter: &F,
        track_renames: bool,
    ) -> BTreeMap<String, CommitBridge> {
        let git2_res = normalize(
            walk_commits_with_backend(repo_path, filter, Backend::Git2, track_renames).unwrap(),
        );
        let gix_res = normalize(
            walk_commits_with_backend(repo_path, filter, Backend::Gix, track_renames).unwrap(),
        );

        assert_eq!(git2_res, gix_res, "git2 vs gix mismatch");
        git2_res
    }

    fn assert_all_backends_match<F: Filter + ?Sized>(
        repo_path: &str,
        filter: &F,
    ) -> BTreeMap<String, CommitBridge> {
        assert_all_backends_match_with_renames(repo_path, filter, false)
    }

    #[test]
    fn parity_basic_and_filter() {
        let tmp = TempDir::new("parity_basic");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2\n")],
            &[],
            "init: add a.txt",
            1_700_000_001,
        );
        commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2_mod\nline3\n")],
            &[],
            "fix: update a.txt",
            1_700_000_002,
        );

        let path = tmp.0.to_str().unwrap();
        let all = assert_all_backends_match(path, &StringFilter::default());
        assert_eq!(all.len(), 2);

        let fix_only =
            assert_all_backends_match(path, &StringFilter::new(false, vec!["FIX".to_string()]));
        assert_eq!(fix_only.len(), 1);
        let commit = fix_only.values().next().unwrap();
        assert_eq!(commit.title, "fix: update a.txt");
        assert_eq!(commit.total_additions, 2);
        assert_eq!(commit.total_deletions, 1);
        assert_eq!(commit.files_changes.len(), 1);
        assert_eq!(commit.files_changes[0].filename, PathBuf::from("a.txt"));
    }

    #[test]
    fn parity_nested_paths_deletions_renames_and_empty_files() {
        let tmp = TempDir::new("parity_edge_cases");
        let repo = Repository::init(&tmp.0).unwrap();

        // Root commit with nested path and empty file
        commit_changes(
            &repo,
            &[
                ("src/main.rs", b"fn main() {\n    println!(\"hi\");\n}\n"),
                ("empty.txt", b""),
            ],
            &[],
            "feat: initial structure",
            1_700_000_010,
        );

        // Exact-content rename (delete + add) + add normal newline-terminated file
        commit_changes(
            &repo,
            &[
                ("src/lib.rs", b"fn main() {\n    println!(\"hi\");\n}\n"),
                ("notes.txt", b"alpha\nbeta\n"),
            ],
            &["src/main.rs"],
            "refactor: move main to lib and add notes",
            1_700_000_020,
        );

        // Delete a file and edit notes
        commit_changes(
            &repo,
            &[("notes.txt", b"alpha\nbeta\ngamma\n")],
            &["empty.txt"],
            "chore: remove empty and extend notes",
            1_700_000_030,
        );

        let path = tmp.0.to_str().unwrap();
        let all = assert_all_backends_match(path, &StringFilter::default());
        assert_eq!(all.len(), 3);
    }

    #[test]
    fn known_difference_missing_trailing_newline() {
        let tmp = TempDir::new("diff_no_eof_nl");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[("no_nl.txt", b"alpha\nbeta")],
            &[],
            "init: no trailing newline",
            1_700_000_040,
        );
        let edit_oid = commit_changes(
            &repo,
            &[("no_nl.txt", b"alpha\nbeta\ngamma")],
            &[],
            "edit: append line after missing trailing newline",
            1_700_000_050,
        );

        let path = tmp.0.to_str().unwrap();
        let git2_map = normalize(
            walk_commits_with_backend(path, &StringFilter::default(), Backend::Git2, false)
                .unwrap(),
        );
        let gix_map = normalize(
            walk_commits_with_backend(path, &StringFilter::default(), Backend::Gix, false).unwrap(),
        );

        let oid_str = edit_oid.to_string();
        // libgit2 / git treats "beta" -> "beta\n" as a changed line (+2, -1)
        assert_eq!(git2_map[&oid_str].total_additions, 2);
        assert_eq!(git2_map[&oid_str].total_deletions, 1);

        // gix (imara-diff) tokenizes lines without counting EOF newline change (+1, -0)
        assert_eq!(gix_map[&oid_str].total_additions, 1);
        assert_eq!(gix_map[&oid_str].total_deletions, 0);
    }

    #[test]
    fn parity_binary_files() {
        let tmp = TempDir::new("parity_binary");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[
                ("readme.md", b"# Title\nHello\n"),
                ("blob.bin", &[0x00, 0x01, 0x02, 0xFF, 0x00, 0x0A]),
            ],
            &[],
            "init: text + binary",
            1_700_000_100,
        );

        commit_changes(
            &repo,
            &[("blob.bin", &[0x00, 0x01, 0x03, 0xFE, 0x00, 0x0A, 0x0B])],
            &[],
            "update: binary blob",
            1_700_000_200,
        );

        let path = tmp.0.to_str().unwrap();
        let all = assert_all_backends_match(path, &StringFilter::default());
        assert_eq!(all.len(), 2);
    }

    #[test]
    fn parity_merge_commit_first_parent() {
        let tmp = TempDir::new("parity_merge");
        let repo = Repository::init(&tmp.0).unwrap();

        let base_oid = commit_changes(
            &repo,
            &[("base.txt", b"base\n")],
            &[],
            "base commit",
            1_700_001_000,
        );
        let base_commit = repo.find_commit(base_oid).unwrap();

        // Create feature branch commit on top of base
        let sig = git2::Signature::new(
            "Test",
            "test@example.com",
            &git2::Time::new(1_700_001_010, 0),
        )
        .unwrap();
        let feature_oid = {
            let workdir = repo.workdir().unwrap();
            fs::write(workdir.join("feature.txt"), b"feat1\nfeat2\n").unwrap();
            let mut idx = repo.index().unwrap();
            idx.add_path(Path::new("feature.txt")).unwrap();
            idx.write().unwrap();
            let tree = repo.find_tree(idx.write_tree().unwrap()).unwrap();
            repo.commit(None, &sig, &sig, "feature commit", &tree, &[&base_commit])
                .unwrap()
        };

        // Reset index/workdir back to base and make a main-branch commit
        let main_oid = {
            let workdir = repo.workdir().unwrap();
            fs::remove_file(workdir.join("feature.txt")).unwrap();
            let mut idx = repo.index().unwrap();
            idx.remove_path(Path::new("feature.txt")).unwrap();
            fs::write(workdir.join("main.txt"), b"main1\n").unwrap();
            idx.add_path(Path::new("main.txt")).unwrap();
            idx.write().unwrap();
            let tree = repo.find_tree(idx.write_tree().unwrap()).unwrap();
            let sig2 = git2::Signature::new(
                "Test",
                "test@example.com",
                &git2::Time::new(1_700_001_020, 0),
            )
            .unwrap();
            repo.commit(
                Some("HEAD"),
                &sig2,
                &sig2,
                "main commit",
                &tree,
                &[&base_commit],
            )
            .unwrap()
        };

        // Create merge commit with parents [main_oid, feature_oid]
        {
            let workdir = repo.workdir().unwrap();
            fs::write(workdir.join("feature.txt"), b"feat1\nfeat2\n").unwrap();
            let mut idx = repo.index().unwrap();
            idx.add_path(Path::new("feature.txt")).unwrap();
            idx.write().unwrap();
            let tree = repo.find_tree(idx.write_tree().unwrap()).unwrap();
            let main_commit = repo.find_commit(main_oid).unwrap();
            let feature_commit = repo.find_commit(feature_oid).unwrap();
            let sig3 = git2::Signature::new(
                "Test",
                "test@example.com",
                &git2::Time::new(1_700_001_030, 0),
            )
            .unwrap();
            repo.commit(
                Some("HEAD"),
                &sig3,
                &sig3,
                "merge feature into main",
                &tree,
                &[&main_commit, &feature_commit],
            )
            .unwrap();
        }

        let path = tmp.0.to_str().unwrap();
        let all = assert_all_backends_match(path, &StringFilter::default());
        assert_eq!(all.len(), 4);
    }

    #[test]
    fn parity_errors_on_missing_and_unborn_repo() {
        for backend in [Backend::Git2, Backend::Gix] {
            let res = walk_commits_with_backend(
                "/nonexistent/path/to/repo",
                &StringFilter::default(),
                backend,
                false,
            );
            assert!(res.is_err(), "{backend:?} should error on missing repo");
        }

        let tmp = TempDir::new("parity_unborn");
        Repository::init(&tmp.0).unwrap();
        let path = tmp.0.to_str().unwrap();
        for backend in [Backend::Git2, Backend::Gix] {
            let res = walk_commits_with_backend(path, &StringFilter::default(), backend, false);
            assert!(res.is_err(), "{backend:?} should error on unborn HEAD");
        }
    }

    #[test]
    fn parity_rename_tracking_opt_in() {
        let tmp = TempDir::new("parity_renames");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[
                (
                    "src/main.rs",
                    b"fn main() {\n    let a = 1;\n    let b = 2;\n    let c = 3;\n    let d = 4;\n    println!(\"{}\", a + b + c + d);\n}\n",
                ),
                (
                    "src/helper.rs",
                    b"pub fn line1() {}\npub fn line2() {}\npub fn line3() {}\npub fn line4() {}\npub fn line5() {}\npub fn line6() {}\n",
                ),
            ],
            &[],
            "init: two files",
            1_700_002_000,
        );

        // Exact rename: src/main.rs -> src/app.rs, plus an unrelated new file
        let exact_oid = commit_changes(
            &repo,
            &[
                (
                    "src/app.rs",
                    b"fn main() {\n    let a = 1;\n    let b = 2;\n    let c = 3;\n    let d = 4;\n    println!(\"{}\", a + b + c + d);\n}\n",
                ),
                ("extra.txt", b"hello\n"),
            ],
            &["src/main.rs"],
            "refactor: exact rename main to app",
            1_700_002_010,
        );

        // Modified rename: src/helper.rs -> src/utils.rs (5 of 6 lines unchanged => >50% similar)
        let mod_oid = commit_changes(
            &repo,
            &[(
                "src/utils.rs",
                b"pub fn line1() {}\npub fn line2() {}\npub fn line3() {}\npub fn line4() {}\npub fn line5() {}\npub fn line6_edited() {}\n",
            )],
            &["src/helper.rs"],
            "refactor: move helper to utils and edit one line",
            1_700_002_020,
        );

        let path = tmp.0.to_str().unwrap();

        // Opt-out (default): renames are reported as separate delete + add with old_filename = None
        let without_renames =
            assert_all_backends_match_with_renames(path, &StringFilter::default(), false);
        let exact_off = &without_renames[&exact_oid.to_string()];
        assert_eq!(exact_off.files_changes.len(), 3);
        assert!(
            exact_off
                .files_changes
                .iter()
                .all(|fc| fc.old_filename.is_none())
        );
        assert_eq!(exact_off.total_additions, 8);
        assert_eq!(exact_off.total_deletions, 7);

        // Opt-in: renames are collapsed into a single FileChange with old_filename = Some(...)
        let with_renames =
            assert_all_backends_match_with_renames(path, &StringFilter::default(), true);
        let exact_on = &with_renames[&exact_oid.to_string()];
        assert_eq!(exact_on.files_changes.len(), 2);
        assert_eq!(exact_on.total_additions, 1);
        assert_eq!(exact_on.total_deletions, 0);

        let app_fc = exact_on
            .files_changes
            .iter()
            .find(|fc| fc.filename == PathBuf::from("src/app.rs"))
            .unwrap();
        assert_eq!(app_fc.old_filename, Some(PathBuf::from("src/main.rs")));
        assert_eq!(app_fc.additions, 0);
        assert_eq!(app_fc.deletions, 0);

        let extra_fc = exact_on
            .files_changes
            .iter()
            .find(|fc| fc.filename == PathBuf::from("extra.txt"))
            .unwrap();
        assert_eq!(extra_fc.old_filename, None);
        assert_eq!(extra_fc.additions, 1);
        assert_eq!(extra_fc.deletions, 0);

        let mod_on = &with_renames[&mod_oid.to_string()];
        assert_eq!(mod_on.files_changes.len(), 1);
        assert_eq!(
            mod_on.files_changes[0].filename,
            PathBuf::from("src/utils.rs")
        );
        assert_eq!(
            mod_on.files_changes[0].old_filename,
            Some(PathBuf::from("src/helper.rs"))
        );
        assert_eq!(mod_on.files_changes[0].additions, 1);
        assert_eq!(mod_on.files_changes[0].deletions, 1);
        assert_eq!(mod_on.total_additions, 1);
        assert_eq!(mod_on.total_deletions, 1);
    }

    #[test]
    fn parity_rule_filter_walk() {
        use crate::filter::{FieldRule, RuleFilter, Template};

        struct CommitTemplate {
            prefix: String,
            body: String,
        }

        impl Template for CommitTemplate {
            const PATTERN: &'static str = r"^(?P<prefix>[a-z]+):\s*(?P<body>.+)";

            fn field(&self, field: &str) -> &str {
                match field {
                    "prefix" => &self.prefix,
                    "body" => &self.body,
                    _ => unreachable!(),
                }
            }

            fn parse(raw: &str, re: &regex::Regex) -> Option<Self> {
                let caps = re.captures(raw)?;
                Some(Self {
                    prefix: caps.name("prefix")?.as_str().to_string(),
                    body: caps.name("body")?.as_str().to_string(),
                })
            }
        }

        let tmp = TempDir::new("parity_rule_filter");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[("a.txt", b"line1\n")],
            &[],
            "init: first commit",
            1_700_001_001,
        );
        let fix_oid = commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2\n")],
            &[],
            "fix: resolve parser issue",
            1_700_001_002,
        );
        commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2\nline3\n")],
            &[],
            "fix: tiny",
            1_700_001_003,
        );

        let path = tmp.0.to_str().unwrap();
        let rule_filter = RuleFilter::<CommitTemplate>::new()
            .unwrap()
            .with_rule("prefix", FieldRule::Equals("fix".to_string()))
            .with_rule("body", FieldRule::MinLen(10));

        let matched = assert_all_backends_match(path, &rule_filter);
        assert_eq!(matched.len(), 1);
        assert!(matched.contains_key(&fix_oid.to_string()));

        // Also test PyRuleFilter (used by the Python interface) across all backends
        let mut py_rule_filter = PyRuleFilter::new(r"^(?P<prefix>[a-z]+):\s*(?P<body>.+)").unwrap();
        py_rule_filter.add_rule("prefix".to_string(), PyFieldRule::equals("fix".to_string()));
        py_rule_filter.add_rule("body".to_string(), PyFieldRule::min_len(10));

        let py_matched = assert_all_backends_match(path, &py_rule_filter);
        assert_eq!(py_matched, matched);
    }

    #[test]
    fn parity_walk_options_include_files_and_stats() {
        use crate::backend::{WalkConfig, stream_commits_with_config, walk_commits_with_config};

        let tmp = TempDir::new("parity_walk_options");
        let repo = Repository::init(&tmp.0).unwrap();

        commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2\n"), ("b.txt", b"hello\n")],
            &[],
            "init: add a and b",
            1_700_003_001,
        );
        commit_changes(
            &repo,
            &[("a.txt", b"line1\nline2_mod\nline3\n")],
            &["b.txt"],
            "fix: modify a and delete b",
            1_700_003_002,
        );

        let path = tmp.0.to_str().unwrap();
        let filter = StringFilter::default();

        // 1. Metadata only (include_files = false, include_stats = false)
        for backend in [Backend::Git2, Backend::Gix] {
            let config = WalkConfig::new()
                .with_backend(backend)
                .with_include_files(false)
                .with_include_stats(false);
            let commits = walk_commits_with_config(path, &filter, &config).unwrap();
            assert_eq!(commits.len(), 2);
            for c in &commits {
                assert!(c.files_changes.is_empty());
                assert_eq!(c.total_additions, 0);
                assert_eq!(c.total_deletions, 0);
            }
        }

        // 2. Tree-only file list without blob line stats (include_files = true, include_stats = false)
        let git2_tree_only = normalize(
            walk_commits_with_config(
                path,
                &filter,
                &WalkConfig::new()
                    .with_backend(Backend::Git2)
                    .with_include_stats(false),
            )
            .unwrap(),
        );
        let gix_tree_only = normalize(
            walk_commits_with_config(
                path,
                &filter,
                &WalkConfig::new()
                    .with_backend(Backend::Gix)
                    .with_include_stats(false),
            )
            .unwrap(),
        );

        assert_eq!(git2_tree_only, gix_tree_only);
        for c in gix_tree_only.values() {
            assert_eq!(c.files_changes.len(), 2);
            assert_eq!(c.num_files_changed(), 2);
            assert_eq!(c.total_additions, 0);
            assert_eq!(c.total_deletions, 0);
            assert!(
                c.files_changes
                    .iter()
                    .all(|fc| fc.additions == 0 && fc.deletions == 0)
            );
        }

        // 3. Streaming parity across all backends
        for backend in [Backend::Git2, Backend::Gix] {
            let config = WalkConfig::new().with_backend(backend);
            let eager = normalize(walk_commits_with_config(path, &filter, &config).unwrap());
            let rx = stream_commits_with_config(path, &config).unwrap();
            let mut streamed = Vec::new();
            for batch in rx {
                streamed.extend(batch.unwrap());
            }
            assert_eq!(
                eager,
                normalize(streamed),
                "{backend:?} streaming vs eager mismatch"
            );
        }
    }

    #[test]
    fn parity_walk_range_from_to() {
        use crate::backend::{WalkConfig, stream_commits_with_config, walk_commits_with_config};

        let tmp = TempDir::new("parity_range");
        let repo = Repository::init(&tmp.0).unwrap();

        let c1 = commit_changes(&repo, &[("a.txt", b"1\n")], &[], "c1", 1_700_000_001).to_string();
        let c2 = commit_changes(&repo, &[("a.txt", b"1\n2\n")], &[], "c2", 1_700_000_002).to_string();
        let c3 = commit_changes(&repo, &[("a.txt", b"1\n2\n3\n")], &[], "c3", 1_700_000_003).to_string();
        let c4 = commit_changes(&repo, &[("a.txt", b"1\n2\n3\n4\n")], &[], "c4", 1_700_000_004).to_string();

        let path = tmp.0.to_str().unwrap();
        let filter = StringFilter::default();

        let assert_range = |from: Option<&str>, to: Option<&str>, expected_oids: &[&str]| {
            let mut expected: Vec<String> = expected_oids.iter().map(|s| s.to_string()).collect();
            expected.sort();

            for backend in [Backend::Git2, Backend::Gix] {
                let config = WalkConfig::new()
                    .with_backend(backend)
                    .with_from(from)
                    .with_to(to);

                let eager = normalize(walk_commits_with_config(path, &filter, &config).unwrap());
                let actual_oids: Vec<String> = eager.keys().cloned().collect();
                assert_eq!(
                    actual_oids, expected,
                    "{backend:?} eager mismatch for from={from:?}, to={to:?}"
                );

                let rx = stream_commits_with_config(path, &config).unwrap();
                let mut streamed = Vec::new();
                for batch in rx {
                    streamed.extend(batch.unwrap());
                }
                assert_eq!(
                    eager,
                    normalize(streamed),
                    "{backend:?} streaming mismatch for from={from:?}, to={to:?}"
                );
            }
        };

        // 1. Neither specified -> all 4 commits
        assert_range(None, None, &[&c1, &c2, &c3, &c4]);
        // 2. Only `from` specified -> c1..HEAD (excludes c1)
        assert_range(Some(&c1), None, &[&c2, &c3, &c4]);
        // 3. Only `to` specified -> ..c3 (includes c1..=c3)
        assert_range(None, Some(&c3), &[&c1, &c2, &c3]);
        // 4. Both `from` and `to` specified -> c1..c3 (excludes c1, includes c2, c3)
        assert_range(Some(&c1), Some(&c3), &[&c2, &c3]);
        // 5. Short OIDs work too
        assert_range(Some(&c1[..7]), Some(&c3[..7]), &[&c2, &c3]);
        // 6. `from == to` -> empty
        assert_range(Some(&c2), Some(&c2), &[]);
        // 7. `from` is a descendant of `to` -> empty
        assert_range(Some(&c4), Some(&c2), &[]);

        // 8. Invalid OIDs error on all backends
        for backend in [Backend::Git2, Backend::Gix] {
            let bad_from = WalkConfig::new()
                .with_backend(backend)
                .with_from(Some("0000000000000000000000000000000000000000"));
            assert!(
                walk_commits_with_config(path, &filter, &bad_from).is_err(),
                "{backend:?} should error on unknown `from`"
            );

            let bad_to = WalkConfig::new()
                .with_backend(backend)
                .with_to(Some("not-a-valid-rev"));
            assert!(
                walk_commits_with_config(path, &filter, &bad_to).is_err(),
                "{backend:?} should error on unknown `to`"
            );
        }
    }

    #[test]
    fn parity_walk_traversal_policy() {
        use crate::backend::{
            TraversalPolicy, WalkConfig, stream_commits_with_config, walk_commits_with_config,
        };

        let tmp = TempDir::new("parity_traversal_policy");
        let repo = Repository::init(&tmp.0).unwrap();

        let root = commit_changes(&repo, &[("a.txt", b"1\n")], &[], "root", 1_700_000_001);
        let root_c = repo.find_commit(root).unwrap();
        let tree = root_c.tree().unwrap();

        let sig_side =
            git2::Signature::new("Test", "test@example.com", &git2::Time::new(1_700_000_002, 0))
                .unwrap();
        let side = repo
            .commit(None, &sig_side, &sig_side, "side", &tree, &[&root_c])
            .unwrap();
        let side_c = repo.find_commit(side).unwrap();

        let sig_main =
            git2::Signature::new("Test", "test@example.com", &git2::Time::new(1_700_000_003, 0))
                .unwrap();
        let main1 = repo
            .commit(
                Some("HEAD"),
                &sig_main,
                &sig_main,
                "main1",
                &tree,
                &[&root_c],
            )
            .unwrap();
        let main1_c = repo.find_commit(main1).unwrap();

        let sig_merge =
            git2::Signature::new("Test", "test@example.com", &git2::Time::new(1_700_000_004, 0))
                .unwrap();
        let merge = repo
            .commit(
                Some("HEAD"),
                &sig_merge,
                &sig_merge,
                "merge",
                &tree,
                &[&main1_c, &side_c],
            )
            .unwrap();

        let path = tmp.0.to_str().unwrap();
        let filter = StringFilter::default();

        let mut full_expected = vec![
            root.to_string(),
            side.to_string(),
            main1.to_string(),
            merge.to_string(),
        ];
        full_expected.sort();

        let mut first_parent_expected =
            vec![root.to_string(), main1.to_string(), merge.to_string()];
        first_parent_expected.sort();

        for backend in [Backend::Git2, Backend::Gix] {
            for (policy, expected) in [
                (TraversalPolicy::FullDag, &full_expected),
                (TraversalPolicy::FirstParent, &first_parent_expected),
            ] {
                let config = WalkConfig::new()
                    .with_backend(backend)
                    .with_traversal_policy(policy);
                let eager = normalize(walk_commits_with_config(path, &filter, &config).unwrap());
                let actual_oids: Vec<String> = eager.keys().cloned().collect();
                assert_eq!(
                    &actual_oids, expected,
                    "{backend:?} eager mismatch for policy={policy:?}"
                );

                let rx = stream_commits_with_config(path, &config).unwrap();
                let mut streamed = Vec::new();
                for batch in rx {
                    streamed.extend(batch.unwrap());
                }
                assert_eq!(
                    eager,
                    normalize(streamed),
                    "{backend:?} streaming mismatch for policy={policy:?}"
                );
            }
        }
    }

    #[test]
    fn walk_config_par_helpers_and_with_filter() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use crate::backend::WalkConfig;

        let tmp = TempDir::new("par_helpers");
        let repo = Repository::init(&tmp.0).unwrap();
        let _c1 = commit_changes(&repo, &[("a.txt", b"1\n")], &[], "feat: init", 1_700_000_001);
        let _c2 = commit_changes(&repo, &[("a.txt", b"1\n2\n")], &[], "fix: bug", 1_700_000_002);
        let path = tmp.0.to_str().unwrap();

        let cfg = WalkConfig::new().with_filter(StringFilter::new(false, vec!["fix".into()]));
        let count = AtomicUsize::new(0);
        cfg.par_for_each(path, |c| {
            assert_eq!(c.short_oid().len(), 7);
            assert!(!c.is_merge());
            count.fetch_add(1, Ordering::Relaxed);
        })
        .unwrap();
        assert_eq!(count.load(Ordering::Relaxed), 1);

        let titles = WalkConfig::new()
            .par_map(path, |c| c.title.clone())
            .unwrap();
        assert_eq!(titles.len(), 2);

        // par_try_map filtering None and short-circuiting on Err
        let filtered = WalkConfig::new()
            .par_try_map(path, |c| -> Result<Option<String>, &'static str> {
                if c.title.contains("fix") {
                    Ok(Some(c.title))
                } else {
                    Ok(None)
                }
            })
            .unwrap()
            .unwrap();
        assert_eq!(filtered, vec!["fix: bug".to_string()]);

        let err_res = WalkConfig::new()
            .par_try_map(path, |_c| -> Result<Option<()>, &'static str> {
                Err("boom")
            })
            .unwrap();
        assert_eq!(err_res, Err("boom"));

        // only_merges skips all non-merge commits across both backends
        for backend in [Backend::Git2, Backend::Gix] {
            let merges = WalkConfig::new()
                .with_backend(backend)
                .with_only_merges(true)
                .par_map(path, |c| c.oid.clone())
                .unwrap();
            assert!(merges.is_empty(), "{backend:?} should yield 0 merges");
        }
    }
}
