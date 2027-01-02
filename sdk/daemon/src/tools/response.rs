use serde::Serialize;

/// Result type for script execution - shared across tools.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ScriptResult {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
    /// Why the daemon counts the run as failed although it exited with status 0.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    /// Why the tests recorded for the task were not looked for in the output.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unchecked: Option<String>,
}

impl ScriptResult {
    pub fn new(code: i32, stdout: String, stderr: String) -> Self {
        Self {
            code,
            stdout,
            stderr,
            reason: None,
            unchecked: None,
        }
    }

    pub fn success(&self) -> bool {
        self.code == 0
    }
}

impl From<crate::util::ScriptOutput> for ScriptResult {
    fn from(output: crate::util::ScriptOutput) -> Self {
        Self::new(output.code, output.stdout, output.stderr)
    }
}

/// Result of a tool invocation, encoded for response.
#[derive(Serialize)]
#[serde(untagged)]
pub enum ToolResult {
    Script(ScriptResult),
    Exploit(super::ExploitRun),
    Empty,
}

impl ToolResult {
    pub fn from_script(result: ScriptResult) -> Self {
        Self::Script(result)
    }

    pub fn empty() -> Self {
        Self::Empty
    }
}
