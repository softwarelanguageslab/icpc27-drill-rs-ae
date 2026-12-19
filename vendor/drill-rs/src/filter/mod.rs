pub mod rule_filter;
pub mod string_filter;

pub use rule_filter::{FieldRule, PyFieldRule, PyRuleFilter, RuleFilter, Template};
pub use string_filter::StringFilter;

/// Common trait for commit message filters evaluated during repository walks.
pub trait Filter: Sync {
    /// Returns `true` if `text` satisfies this filter.
    fn matches(&self, text: &str) -> bool;
}

/// Python-facing filter union accepting either [`StringFilter`] or [`PyRuleFilter`].
#[derive(Clone, Debug, pyo3::FromPyObject)]
pub enum PyFilter {
    String(StringFilter),
    Rule(PyRuleFilter),
}

impl Default for PyFilter {
    fn default() -> Self {
        Self::String(StringFilter::default())
    }
}

impl Filter for PyFilter {
    fn matches(&self, text: &str) -> bool {
        match self {
            Self::String(f) => f.matches(text),
            Self::Rule(f) => f.matches(text),
        }
    }
}
