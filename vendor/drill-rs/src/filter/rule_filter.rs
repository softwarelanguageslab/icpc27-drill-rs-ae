use std::collections::HashMap;
use std::marker::PhantomData;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::filter::Filter;

pub trait Template {
    const PATTERN: &'static str;
    /// Returns the value of the named field.
    fn field(self: &Self, field: &str) -> &str;

    /// Parses `raw` into `Self` using `re`, returning `None` if it does not match.
    fn parse(raw: &str, re: &regex::Regex) -> Option<Self>
    where
        Self: Sized;
}

pub struct RuleFilter<T> {
    re: regex::Regex, // compiled regex
    rules: Vec<(String, FieldRule)>,
    _marker: PhantomData<fn() -> T>,
}

impl<T> RuleFilter<T>
where
    T: Template,
{
    /// Compiles `T::PATTERN` and creates a filter with no rules.
    ///
    /// ```rust,ignore
    /// let filter = RuleFilter::<CommitMsg>::new()?;
    /// ```
    pub fn new() -> Result<Self, regex::Error> {
        Ok(Self {
            re: regex::Regex::new(T::PATTERN)?,
            rules: Vec::new(),
            _marker: PhantomData,
        })
    }

    /// Appends a rule for `field` and returns `self` for chaining.
    ///
    /// ```rust,ignore
    /// let filter = RuleFilter::<CommitMsg>::new()?
    ///     .with_rule("kind", FieldRule::Equals("fix".into()));
    /// ```
    pub fn with_rule(mut self, field: impl Into<String>, rule: FieldRule) -> Self {
        self.rules.push((field.into(), rule));
        self
    }

    /// Appends a rule for `field` in place.
    ///
    /// ```rust,ignore
    /// filter.add_rule("body", FieldRule::NotEmpty);
    /// ```
    pub fn add_rule(&mut self, field: impl Into<String>, rule: FieldRule) -> &mut Self {
        self.rules.push((field.into(), rule));
        self
    }

    /// Parses `raw` into `T` without evaluating rules.
    ///
    /// ```rust,ignore
    /// if let Some(msg) = filter.parse("fix: parser") {
    ///     println!("{}", msg.field("kind"));
    /// }
    /// ```
    pub fn parse(&self, raw: &str) -> Option<T> {
        T::parse(raw, &self.re)
    }

    /// Returns `true` if `parsed` satisfies all configured rules.
    ///
    /// ```rust,ignore
    /// if let Some(msg) = filter.parse("fix: parser") {
    ///     assert!(filter.check(&msg));
    /// }
    /// ```
    pub fn check(&self, parsed: &T) -> bool {
        self.rules
            .iter()
            .all(|(field, rule)| rule.check(parsed.field(field)))
    }

    /// Returns `true` if `raw` parses as `T` and satisfies all rules.
    ///
    /// ```rust,ignore
    /// assert!(filter.matches("fix: parser"));
    /// ```
    pub fn matches(&self, raw: &str) -> bool {
        self.parse(raw).is_some_and(|parsed| self.check(&parsed))
    }

    /// Parses `raw` and returns it only if all rules pass.
    ///
    /// ```rust,ignore
    /// if let Some(msg) = filter.filter_parse("fix: parser") {
    ///     println!("{}", msg.field("body"));
    /// }
    /// ```
    pub fn filter_parse(&self, raw: &str) -> Option<T> {
        self.parse(raw).filter(|parsed| self.check(parsed))
    }
}

impl<T: Template> Filter for RuleFilter<T> {
    fn matches(&self, text: &str) -> bool {
        RuleFilter::matches(self, text)
    }
}

#[derive(Clone, Debug)]
pub enum FieldRule {
    NotEmpty,
    Equals(String),
    Contains(String),
    Matches(regex::Regex),
    MinLen(usize),
}

impl FieldRule {
    /// Returns `true` if `val` satisfies this rule.
    ///
    /// ```
    /// use drill_rs::filter::FieldRule;
    ///
    /// assert!(FieldRule::MinLen(3).check("fix"));
    /// ```
    pub fn check(&self, val: &str) -> bool {
        match self {
            Self::NotEmpty => !val.is_empty(),
            Self::Equals(target) => val == target,
            Self::Contains(sub) => val.contains(sub),
            Self::Matches(re) => re.is_match(val),
            Self::MinLen(len) => val.len() >= *len,
        }
    }
}

/// Python-facing wrapper for [`FieldRule`].
#[pyclass(name = "FieldRule")]
#[derive(Clone, Debug)]
pub struct PyFieldRule(pub FieldRule);

#[pymethods]
impl PyFieldRule {
    /// Matches non-empty field values.
    ///
    /// ```python
    /// rule = FieldRule.not_empty()
    /// assert rule.check("fix")
    /// ```
    #[staticmethod]
    pub fn not_empty() -> Self {
        Self(FieldRule::NotEmpty)
    }

    /// Matches field values equal to `target`.
    ///
    /// ```python
    /// rule = FieldRule.equals("fix")
    /// assert rule.check("fix")
    /// ```
    #[staticmethod]
    pub fn equals(target: String) -> Self {
        Self(FieldRule::Equals(target))
    }

    /// Matches field values containing `sub`.
    ///
    /// ```python
    /// rule = FieldRule.contains("bug")
    /// assert rule.check("fix bug")
    /// ```
    #[staticmethod]
    pub fn contains(sub: String) -> Self {
        Self(FieldRule::Contains(sub))
    }

    /// Matches field values matching the regular expression `pattern`.
    ///
    /// ```python
    /// rule = FieldRule.matches(r"^JIRA-\d+$")
    /// assert rule.check("JIRA-42")
    /// ```
    #[staticmethod]
    pub fn matches(pattern: &str) -> PyResult<Self> {
        let re = regex::Regex::new(pattern).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self(FieldRule::Matches(re)))
    }

    /// Matches field values with byte length at least `len`.
    ///
    /// ```python
    /// rule = FieldRule.min_len(3)
    /// assert rule.check("fix")
    /// ```
    #[staticmethod]
    pub fn min_len(len: usize) -> Self {
        Self(FieldRule::MinLen(len))
    }

    /// Returns `true` if `val` satisfies this rule.
    ///
    /// ```python
    /// assert FieldRule.equals("fix").check("fix")
    /// ```
    pub fn check(&self, val: &str) -> bool {
        self.0.check(val)
    }
}

/// Python-facing rule filter using named regex capture groups.
#[pyclass(name = "RuleFilter")]
#[derive(Clone, Debug)]
pub struct PyRuleFilter {
    re: regex::Regex,
    rules: Vec<(String, FieldRule)>,
}

impl PyRuleFilter {
    /// Extracts named capture groups from `raw`, defaulting unmatched optional groups to `""`.
    fn extract_fields(&self, raw: &str) -> Option<HashMap<String, String>> {
        let caps = self.re.captures(raw)?;
        let mut fields = HashMap::new();
        for name in self.re.capture_names().flatten() {
            let val = caps.name(name).map_or("", |m| m.as_str());
            fields.insert(name.to_string(), val.to_string());
        }
        Some(fields)
    }

    /// Evaluates rules directly against borrowed regex captures without heap allocations.
    fn check_captures(&self, caps: &regex::Captures<'_>) -> bool {
        self.rules.iter().all(|(field, rule)| {
            let val = caps.name(field).map_or("", |m| m.as_str());
            rule.check(val)
        })
    }

    /// Returns `true` if `fields` satisfies all configured rules.
    fn check_map(&self, fields: &HashMap<String, String>) -> bool {
        self.rules.iter().all(|(field, rule)| {
            let val = fields.get(field).map_or("", String::as_str);
            rule.check(val)
        })
    }
}

#[pymethods]
impl PyRuleFilter {
    /// Creates a rule filter by compiling `pattern` with named capture groups.
    ///
    /// ```python
    /// from drill_rs import FieldRule, RuleFilter
    ///
    /// rf = RuleFilter(r"^(?P<type>\w+):\s*(?P<msg>.+)")
    /// ```
    #[new]
    pub fn new(pattern: &str) -> PyResult<Self> {
        let re = regex::Regex::new(pattern).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            re,
            rules: Vec::new(),
        })
    }

    /// Appends a rule for `field` and returns `self` for chaining.
    ///
    /// ```python
    /// rf = RuleFilter(r"^(?P<type>\w+):\s*(?P<msg>.+)").with_rule("type", FieldRule.equals("fix"))
    /// ```
    pub fn with_rule<'py>(
        mut slf: PyRefMut<'py, Self>,
        field: String,
        rule: PyFieldRule,
    ) -> PyRefMut<'py, Self> {
        slf.rules.push((field, rule.0));
        slf
    }

    /// Appends a rule for `field` in place.
    ///
    /// ```python
    /// rf.add_rule("msg", FieldRule.min_len(5))
    /// ```
    pub fn add_rule(&mut self, field: String, rule: PyFieldRule) {
        self.rules.push((field, rule.0));
    }

    /// Extracts named capture groups from `raw`, returning `None` if `pattern` does not match.
    ///
    /// ```python
    /// fields = rf.parse("fix: handle null")
    /// if fields is not None:
    ///     print(fields["type"], fields["msg"])
    /// ```
    pub fn parse(&self, raw: &str) -> Option<HashMap<String, String>> {
        self.extract_fields(raw)
    }

    /// Returns `true` if `fields` satisfies all configured rules.
    ///
    /// ```python
    /// assert rf.check({"type": "fix", "msg": "handle null"})
    /// ```
    pub fn check(&self, fields: HashMap<String, String>) -> bool {
        self.check_map(&fields)
    }

    /// Returns `true` if `raw` matches the pattern and satisfies all rules.
    ///
    /// ```python
    /// assert rf.matches("fix: handle null")
    /// ```
    pub fn matches(&self, raw: &str) -> bool {
        if self.rules.is_empty() {
            return self.re.is_match(raw);
        }
        self.re
            .captures(raw)
            .is_some_and(|caps| self.check_captures(&caps))
    }

    /// Parses `raw` and returns the extracted fields only if all rules pass.
    ///
    /// ```python
    /// if (fields := rf.filter_parse("fix: handle null")) is not None:
    ///     print(fields["msg"])
    /// ```
    pub fn filter_parse(&self, raw: &str) -> Option<HashMap<String, String>> {
        let caps = self.re.captures(raw)?;
        if !self.check_captures(&caps) {
            return None;
        }
        let mut fields = HashMap::new();
        for name in self.re.capture_names().flatten() {
            let val = caps.name(name).map_or("", |m| m.as_str());
            fields.insert(name.to_string(), val.to_string());
        }
        Some(fields)
    }
}

impl Filter for PyRuleFilter {
    fn matches(&self, text: &str) -> bool {
        PyRuleFilter::matches(self, text)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TestTemplate {
        subject: String,
        body: String,
    }

    impl Template for TestTemplate {
        const PATTERN: &'static str = r"\(([^)]*)\)\s*:\s*(.*)";

        fn field(self: &Self, field: &str) -> &str {
            match field {
                "subject" => &self.subject,
                "body" => &self.body,
                _ => unreachable!(),
            }
        }

        fn parse(raw: &str, re: &regex::Regex) -> Option<Self> {
            if let Some(cap) = re.captures(raw) {
                let (_, [subject, body]) = cap.extract();
                return Some(Self {
                    subject: subject.to_string(),
                    body: body.to_string(),
                });
            }
            None
        }
    }

    #[test]
    fn test_parse() {
        let rule = RuleFilter::<TestTemplate>::new().unwrap();
        let raw = "(greetings) : from jessica";
        let extracted = rule.parse(raw).unwrap();

        assert_eq!(extracted.body, "from jessica".to_string());
        assert_eq!(extracted.subject, "greetings".to_string());
    }

    #[test]
    fn test_empty_rules_matches_valid_template_only() {
        let filter = RuleFilter::<TestTemplate>::new().unwrap();

        assert!(filter.matches("(feat) : add rule filter"));
        assert!(!filter.matches("not matching template"));
        assert!(filter.filter_parse("(feat) : add rule filter").is_some());
        assert!(filter.filter_parse("not matching template").is_none());
    }

    #[test]
    fn test_field_rule_variants_via_rule_filter() {
        let re = regex::Regex::new(r"^from \w+$").unwrap();
        let mut filter = RuleFilter::<TestTemplate>::new()
            .unwrap()
            .with_rule("subject", FieldRule::NotEmpty)
            .with_rule("subject", FieldRule::Equals("greetings".to_string()))
            .with_rule("body", FieldRule::Contains("jessica".to_string()))
            .with_rule("body", FieldRule::MinLen(12));
        filter.add_rule("body", FieldRule::Matches(re));

        assert!(filter.matches("(greetings) : from jessica"));

        let parsed = filter.filter_parse("(greetings) : from jessica").unwrap();
        assert_eq!(parsed.subject, "greetings");
        assert_eq!(parsed.body, "from jessica");
        assert!(filter.check(&parsed));

        // Fails Equals on subject
        assert!(!filter.matches("(farewell) : from jessica"));
        assert!(filter.filter_parse("(farewell) : from jessica").is_none());

        // Fails NotEmpty on subject
        assert!(!filter.matches("() : from jessica"));

        // Fails Contains on body
        assert!(!filter.matches("(greetings) : from alice"));

        // Fails MinLen on body (len < 12)
        assert!(!filter.matches("(greetings) : jessica"));

        // Fails Matches regex on body
        assert!(!filter.matches("(greetings) : by jessica today"));
    }
}
