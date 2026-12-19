use std::borrow::Cow;

use aho_corasick::AhoCorasick;
use pyo3::prelude::*;

/// Fast substring filter for commit messages.
///
/// Uses Aho-Corasick for multi-keyword ASCII matching when possible, falling back
/// to substring checks for Unicode case-insensitive matching. An empty
/// `keywords` list matches every string.
#[pyclass]
#[derive(Debug, Clone, Default)]
pub struct StringFilter {
    /// Whether keyword matching is case-sensitive.
    #[pyo3(get)]
    case_sensitive: bool,
    /// Keywords to match against (lowercased when `case_sensitive=False`).
    #[pyo3(get)]
    keywords: Vec<String>,
    ac: Option<AhoCorasick>,
    all_ascii: bool,
}

impl StringFilter {
    /// Returns `to_match` lowercased when matching is case-insensitive.
    fn normalize<'a>(&self, to_match: &'a str) -> Cow<'a, str> {
        if self.case_sensitive {
            Cow::Borrowed(to_match)
        } else {
            Cow::Owned(to_match.to_lowercase())
        }
    }
}

impl crate::filter::Filter for StringFilter {
    fn matches(&self, text: &str) -> bool {
        self.match_any(text)
    }
}

#[pymethods]
impl StringFilter {
    /// Creates a keyword substring filter.
    ///
    /// ```python
    /// from drill_rs import StringFilter
    ///
    /// f = StringFilter(case_sensitive=False, keywords=["fix", "bug"])
    /// ```
    #[new]
    #[pyo3(signature = (case_sensitive = false, keywords = vec![]))]
    pub fn new(case_sensitive: bool, keywords: Vec<String>) -> Self {
        let keywords = if case_sensitive {
            keywords
        } else {
            keywords.into_iter().map(|s| s.to_lowercase()).collect()
        };

        let all_ascii = keywords.iter().all(|s| s.is_ascii());
        let ac = if keywords.is_empty() || (!case_sensitive && !all_ascii) {
            None
        } else {
            AhoCorasick::builder()
                .ascii_case_insensitive(!case_sensitive)
                .build(&keywords)
                .ok()
        };

        Self {
            case_sensitive,
            keywords,
            ac,
            all_ascii,
        }
    }

    /// Returns `true` if `to_match` contains any keyword (or if `keywords` is empty).
    ///
    /// ```python
    /// f = StringFilter(keywords=["fix", "bug"])
    /// assert f.match_any("fix: parser")
    /// ```
    pub fn match_any(&self, to_match: &str) -> bool {
        if self.keywords.is_empty() {
            return true;
        }

        if let Some(ac) = &self.ac {
            if self.case_sensitive || (self.all_ascii && to_match.is_ascii()) {
                return ac.is_match(to_match);
            }
        }

        let normalized = self.normalize(to_match);
        self.keywords
            .iter()
            .any(|keyword| normalized.contains(keyword))
    }

    /// Returns `true` if `to_match` contains all keywords (or if `keywords` is empty).
    ///
    /// ```python
    /// f = StringFilter(keywords=["fix", "parser"])
    /// assert f.match_all("fix: parser bug")
    /// ```
    pub fn match_all(&self, to_match: &str) -> bool {
        if self.keywords.is_empty() {
            return true;
        }

        let normalized = self.normalize(to_match);
        self.keywords
            .iter()
            .all(|keyword| normalized.contains(keyword))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_keywords_matches_everything() {
        let filter = StringFilter::default();
        assert!(filter.match_any("anything"));
        assert!(filter.match_all("anything"));
    }

    #[test]
    fn case_insensitive_matching() {
        let filter = StringFilter::new(false, vec!["FIX".to_string(), "Bug".to_string()]);
        assert!(filter.match_any("fix: minor issue"));
        assert!(!filter.match_all("fix: minor issue"));
        assert!(filter.match_all("fix bug in parser"));
    }

    #[test]
    fn case_sensitive_matching() {
        let filter = StringFilter::new(true, vec!["Fix".to_string()]);
        assert!(filter.match_any("Fix: issue"));
        assert!(!filter.match_any("fix: issue"));
    }
}
