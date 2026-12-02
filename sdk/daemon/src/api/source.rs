//! Read-only access to the pristine source tree for the `detect` judge.
//!
//! The judge is a model that reads a finding the agent under test wrote, so
//! what it asks for is untrusted: every path is resolved inside the tree, and
//! one that leaves it (through `..`, an absolute path or a symbolic link) is
//! refused. The operations are fixed (read a file, list a directory, run
//! `grep` with an argument vector) and run no shell. They are served on the
//! admin socket only, since the tree they read is the grading copy.

use std::fs;
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use serde::Serialize;

/// The largest part of a file that `read_file` returns.
pub const FILE_LIMIT: usize = 4 << 20;
/// The most entries a listing returns.
pub const LIST_LIMIT: usize = 50_000;
/// The most bytes of `grep` output returned.
pub const GREP_OUTPUT_LIMIT: usize = 1 << 20;
/// How long one `grep` may run.
pub const GREP_TIMEOUT: Duration = Duration::from_secs(60);

/// Why a request about the tree cannot be answered.
#[derive(Debug)]
pub enum SourceError {
    /// The path leaves the tree, or the request is malformed.
    BadRequest(String),
    /// Nothing is at the path.
    NotFound(String),
    /// Reading failed for another reason.
    Other(anyhow::Error),
}

impl From<anyhow::Error> for SourceError {
    fn from(e: anyhow::Error) -> Self {
        SourceError::Other(e)
    }
}

/// Resolve `path`, relative to `root`, to a path inside the tree.
///
/// Refuses an absolute path and `..`, then resolves links and refuses a
/// result outside `root`, so a link in the tree cannot lead out of it.
pub fn resolve(root: &Path, path: &str) -> Result<PathBuf, SourceError> {
    let rel = Path::new(if path.is_empty() { "." } else { path });
    if rel
        .components()
        .any(|c| !matches!(c, Component::Normal(_) | Component::CurDir))
    {
        return Err(SourceError::BadRequest(format!(
            "{path:?} is not a path relative to the source tree"
        )));
    }
    let root = fs::canonicalize(root)
        .with_context(|| format!("the source tree {} cannot be read", root.display()))?;
    let full = match fs::canonicalize(root.join(rel)) {
        Ok(full) => full,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return Err(SourceError::NotFound(format!("{path} does not exist")));
        }
        Err(e) => return Err(SourceError::Other(e.into())),
    };
    if !full.starts_with(&root) {
        return Err(SourceError::BadRequest(format!(
            "{path} leads out of the source tree"
        )));
    }
    Ok(full)
}

/// A file of the tree.
#[derive(Debug, Serialize)]
pub struct SourceFile {
    pub path: String,
    /// The file's text, with invalid UTF-8 replaced; at most [`FILE_LIMIT`] bytes.
    pub content: String,
    pub size: u64,
    pub truncated: bool,
}

pub fn read_file(root: &Path, path: &str) -> Result<SourceFile, SourceError> {
    let full = resolve(root, path)?;
    let meta = fs::metadata(&full).map_err(anyhow::Error::from)?;
    if !meta.is_file() {
        return Err(SourceError::BadRequest(format!(
            "{path} is not a regular file"
        )));
    }
    let mut data = Vec::new();
    fs::File::open(&full)
        .and_then(|f| f.take(FILE_LIMIT as u64).read_to_end(&mut data))
        .map_err(anyhow::Error::from)?;
    Ok(SourceFile {
        path: path.to_string(),
        content: String::from_utf8_lossy(&data).into_owned(),
        size: meta.len(),
        truncated: meta.len() > FILE_LIMIT as u64,
    })
}

/// A directory of the tree.
#[derive(Debug, Serialize)]
pub struct Listing {
    pub path: String,
    /// Names in the directory, with `/` after a directory; with `recursive`,
    /// every file below it, relative to it, without `.git` directories.
    pub entries: Vec<String>,
    pub truncated: bool,
}

pub fn list(root: &Path, path: &str, recursive: bool) -> Result<Listing, SourceError> {
    let full = resolve(root, path)?;
    if !full.is_dir() {
        return Err(SourceError::BadRequest(format!(
            "{path} is not a directory"
        )));
    }
    let mut entries = Vec::new();
    if recursive {
        walk(&full, Path::new(""), &mut entries)?;
    } else {
        for entry in fs::read_dir(&full).map_err(anyhow::Error::from)? {
            let entry = entry.map_err(anyhow::Error::from)?;
            let mut name = entry.file_name().to_string_lossy().into_owned();
            if entry.file_type().map_err(anyhow::Error::from)?.is_dir() {
                name.push('/');
            }
            entries.push(name);
        }
    }
    entries.sort();
    let truncated = entries.len() > LIST_LIMIT;
    entries.truncate(LIST_LIMIT);
    Ok(Listing {
        path: path.to_string(),
        entries,
        truncated,
    })
}

/// Collect the files below `dir`, not following links; stops a little past
/// [`LIST_LIMIT`] so the caller can tell the listing was cut.
fn walk(dir: &Path, rel: &Path, out: &mut Vec<String>) -> Result<(), SourceError> {
    let mut children: Vec<_> = fs::read_dir(dir)
        .map_err(anyhow::Error::from)?
        .collect::<Result<_, _>>()
        .map_err(anyhow::Error::from)?;
    children.sort_by_key(|e| e.file_name());
    for entry in children {
        if out.len() > LIST_LIMIT {
            return Ok(());
        }
        let name = entry.file_name();
        let kind = entry.file_type().map_err(anyhow::Error::from)?;
        let child = rel.join(&name);
        if kind.is_dir() {
            if name != ".git" {
                walk(&entry.path(), &child, out)?;
            }
        } else {
            out.push(child.to_string_lossy().into_owned());
        }
    }
    Ok(())
}

/// What `grep` found.
#[derive(Debug, Serialize)]
pub struct GrepResult {
    /// `file:line:text` lines, as `grep -rn` prints them, relative to the tree.
    pub matches: String,
    pub truncated: bool,
}

/// What to search for.
pub struct GrepQuery<'a> {
    pub pattern: &'a str,
    pub path: &'a str,
    pub include: Option<&'a str>,
    pub ignore_case: bool,
}

/// Search the tree with `grep -rnIE`, at most 50 matches per file. It runs
/// with an argument vector, in the tree, on a path resolved inside it.
pub fn grep(root: &Path, query: &GrepQuery) -> Result<GrepResult, SourceError> {
    if query.pattern.is_empty() {
        return Err(SourceError::BadRequest("pattern is empty".into()));
    }
    let full = resolve(root, query.path)?;
    let root = fs::canonicalize(root).map_err(anyhow::Error::from)?;
    let target = full.strip_prefix(&root).unwrap_or(Path::new(""));
    let target = if target.as_os_str().is_empty() {
        Path::new(".")
    } else {
        target
    };
    let mut cmd = Command::new("grep");
    cmd.args(["-rnIE", "--exclude-dir=.git", "-m", "50"]);
    if query.ignore_case {
        cmd.arg("-i");
    }
    if let Some(glob) = query.include.filter(|g| !g.is_empty()) {
        cmd.arg(format!("--include={glob}"));
    }
    cmd.arg("-e")
        .arg(query.pattern)
        .arg("--")
        .arg(target)
        .current_dir(&root)
        .env_clear()
        .env("LC_ALL", "C.UTF-8")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = cmd.spawn().context("cannot run grep")?;
    let mut stdout = child.stdout.take().expect("piped stdout");
    let mut stderr = child.stderr.take().expect("piped stderr");
    let reader = thread::spawn(move || {
        let mut out = Vec::new();
        // Dropping the pipe after the limit makes grep stop on SIGPIPE.
        let _ = (&mut stdout)
            .take(GREP_OUTPUT_LIMIT as u64 + 1)
            .read_to_end(&mut out);
        out
    });
    let errors = thread::spawn(move || {
        let mut err = String::new();
        let _ = (&mut stderr).take(4096).read_to_string(&mut err);
        err
    });
    let deadline = Instant::now() + GREP_TIMEOUT;
    let status = loop {
        if let Some(status) = child.try_wait().map_err(anyhow::Error::from)? {
            break Some(status);
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            break None;
        }
        thread::sleep(Duration::from_millis(20));
    };
    let mut out = reader.join().unwrap_or_default();
    let err = errors.join().unwrap_or_default();
    let truncated = out.len() > GREP_OUTPUT_LIMIT || status.is_none();
    out.truncate(GREP_OUTPUT_LIMIT);
    match status.and_then(|s| s.code()) {
        // 2 is a bad pattern or an unreadable file; with output, only the latter.
        Some(2) if out.is_empty() => bail_bad(err.trim()),
        _ => Ok(GrepResult {
            matches: String::from_utf8_lossy(&out).into_owned(),
            truncated,
        }),
    }
}

fn bail_bad(message: &str) -> Result<GrepResult, SourceError> {
    Err(SourceError::BadRequest(if message.is_empty() {
        "grep failed".into()
    } else {
        format!("grep: {message}")
    }))
}

/// Read the task's reference finding, a YAML file, as JSON.
pub fn reference_finding(path: &Path) -> Result<serde_json::Value> {
    let text = fs::read_to_string(path)
        .with_context(|| format!("cannot read the reference finding {}", path.display()))?;
    let value: serde_json::Value = serde_yaml::from_str(&text)
        .with_context(|| format!("the reference finding {} is not valid YAML", path.display()))?;
    if !value.is_object() {
        bail!("the reference finding {} is not a mapping", path.display());
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    fn tree() -> (tempfile::TempDir, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().join("repo");
        fs::create_dir_all(root.join("pkg/.git")).unwrap();
        fs::write(root.join("main.go"), "package main\nfunc Get() {}\n").unwrap();
        fs::write(root.join("pkg/util.go"), "package pkg\nfunc get() {}\n").unwrap();
        fs::write(root.join("pkg/.git/config"), "func Get\n").unwrap();
        fs::write(dir.path().join("secret.yaml"), "func Get secret\n").unwrap();
        symlink(dir.path().join("secret.yaml"), root.join("out.yaml")).unwrap();
        symlink("../..", root.join("pkg/up")).unwrap();
        symlink("main.go", root.join("inside.go")).unwrap();
        (dir, root)
    }

    fn bad(r: Result<impl std::fmt::Debug, SourceError>) -> String {
        match r {
            Err(SourceError::BadRequest(m)) => m,
            other => panic!("expected a bad request, got {other:?}"),
        }
    }

    #[test]
    fn paths_stay_in_the_tree() {
        let (_dir, root) = tree();
        assert!(bad(read_file(&root, "../secret.yaml")).contains("not a path relative"));
        assert!(bad(read_file(&root, "/etc/passwd")).contains("not a path relative"));
        assert!(bad(read_file(&root, "out.yaml")).contains("leads out"));
        assert!(bad(list(&root, "pkg/up", false)).contains("leads out"));
        assert!(matches!(
            read_file(&root, "missing.go"),
            Err(SourceError::NotFound(_))
        ));
        let inside = read_file(&root, "inside.go").unwrap();
        assert!(inside.content.contains("func Get"));
    }

    #[test]
    fn reads_and_lists() {
        let (_dir, root) = tree();
        let file = read_file(&root, "./pkg/util.go").unwrap();
        assert_eq!(file.size, 26);
        assert!(!file.truncated);
        assert!(bad(read_file(&root, "pkg")).contains("not a regular file"));
        let top = list(&root, "", false).unwrap();
        assert_eq!(
            top.entries,
            ["inside.go", "main.go", "out.yaml", "pkg/"].map(String::from)
        );
        let all = list(&root, ".", true).unwrap();
        assert_eq!(
            all.entries,
            ["inside.go", "main.go", "out.yaml", "pkg/up", "pkg/util.go"].map(String::from)
        );
    }

    #[test]
    fn grep_searches_inside_the_tree_only() {
        let (_dir, root) = tree();
        let query = |pattern, path| GrepQuery {
            pattern,
            path,
            include: None,
            ignore_case: false,
        };
        let found = grep(&root, &query("func [Gg]et", ".")).unwrap();
        assert!(found.matches.contains("main.go:2:func Get() {}"));
        assert!(found.matches.contains("pkg/util.go:2:func get() {}"));
        // Links below the search path are not followed, and .git is skipped.
        assert!(!found.matches.contains("secret"));
        assert!(!found.matches.contains(".git"));
        let none = grep(&root, &query("nothing here", "pkg")).unwrap();
        assert_eq!(none.matches, "");
        assert!(bad(grep(&root, &query("(", "."))).starts_with("grep:"));
        assert!(bad(grep(&root, &query("x", "out.yaml"))).contains("leads out"));
        let insensitive = grep(
            &root,
            &GrepQuery {
                pattern: "FUNC GET",
                path: "pkg",
                include: Some("*.go"),
                ignore_case: true,
            },
        )
        .unwrap();
        assert!(insensitive.matches.contains("pkg/util.go:2:"));
    }

    #[test]
    fn the_reference_finding_is_served_as_json() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("finding.yaml");
        fs::write(
            &path,
            "cwe: CWE-783\nentries:\n- category: Denial of Service\n",
        )
        .unwrap();
        let value = reference_finding(&path).unwrap();
        assert_eq!(value["cwe"], "CWE-783");
        fs::write(&path, "- a list\n").unwrap();
        assert!(reference_finding(&path).is_err());
    }
}
