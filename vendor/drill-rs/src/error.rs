use pyo3::{exceptions::PyRuntimeError, prelude::*};

#[derive(Debug)]
pub struct DrillError {
    pub message: String,
}

impl DrillError {
    /// Creates a new error with the given message.
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }

    /// Creates an error by formatting `prefix` and `err`.
    pub fn from_err(prefix: &str, err: impl std::fmt::Display) -> Self {
        Self::new(format!("{prefix}: {err}"))
    }
}

impl std::fmt::Display for DrillError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for DrillError {}

impl From<git2::Error> for DrillError {
    fn from(err: git2::Error) -> Self {
        Self::new(format!("Git error: {}", err))
    }
}

impl From<DrillError> for PyErr {
    fn from(err: DrillError) -> Self {
        PyRuntimeError::new_err(err.message)
    }
}
