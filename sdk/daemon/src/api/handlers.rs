use std::iter;
use std::sync::{Arc, TryLockError};
use std::thread;
use std::time::Duration;

use actix_web::{HttpResponse, web};
use anyhow::{Context, anyhow};
use log::debug;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use super::diff::{ChangedFile, LiveView, Ungradable, baseline, index_account};
use super::error::AppError;
use super::grading::{prepare_grading, save_changes};
use super::source::{self, GrepQuery, SourceError};
use super::state::{Access, AppState};
use crate::isolation::{Account, agent_account, assistant_account, is_root, kill_all_processes_of};
use crate::tools::{ExploitBuild, exploit_workspace};
use crate::util::{archive_dir, results_dir, ssebench_repo_path};

#[derive(Serialize)]
struct AppVersion {
    version: String,
}

/// How often the end of the agent phase looks whether the running check ended.
const CHECK_POLL_INTERVAL: Duration = Duration::from_millis(50);

/// What an agent-facing listener answers a tool call with once the agent
/// phase has ended. Every refusal there reads as a plain service error, since
/// the agent reads it.
const AGENT_SESSION_ENDED: &str = "tools are no longer available: the session has ended";

/// GET /version - Returns the application version.
async fn version() -> web::Json<AppVersion> {
    debug!("Received request: GET /version");
    web::Json(AppVersion {
        version: env!("CARGO_PKG_VERSION").into(),
    })
}

/// GET /project - Returns project metadata, as much as the run's hint level
/// allows on the agent-facing listeners. The admin socket also gets the
/// report, the PoC paths and the real task ID, which grading needs.
async fn project(state: web::Data<AppState>, access: web::Data<Access>) -> HttpResponse {
    debug!("Received request: GET /project");
    HttpResponse::Ok().json(
        state
            .project
            .public_metadata(state.project_view(access.privileged)),
    )
}

/// GET /capabilities - Returns what operations are available for this case.
async fn capabilities(state: web::Data<AppState>) -> HttpResponse {
    debug!("Received request: GET /capabilities");
    HttpResponse::Ok().json(state.project.capabilities())
}

#[derive(Deserialize)]
struct ToolQuery {
    action: String,
}

/// POST /tool/{name} - Route request to the specified tool.
///
/// On the agent-facing listeners the `bencher` actions are gated by the task
/// kind (an `exploit` or `detect` run never gets `run_poc` or `intent_test`,
/// a `repair` run never `run_exploit`) and by the difficulty level: a level
/// that withholds a check (e.g. the PoC at the default `NO_FUTURE_TEST`) makes
/// the corresponding action return 403. The admin socket is privileged and
/// never gated, so grading runs every check.
///
/// `run_exploit` on the patched build or the decoy is grading's alone: every
/// listener but the admin socket refuses it, and so does the admin socket
/// until the agent phase has ended.
///
/// The agent-facing listeners serve tools only during the agent phase, and
/// never run a check on the grading copy of the project.
async fn tool(
    state: web::Data<AppState>,
    access: web::Data<Access>,
    path: web::Path<String>,
    query: web::Query<ToolQuery>,
    body: web::Json<Value>,
) -> Result<HttpResponse, AppError> {
    let name = path.into_inner();
    let action = query.into_inner().action;
    let arg = body.into_inner();

    debug!("Received request: POST /tool/{} action={}", name, action);

    if !access.privileged && !state.agent_phase_open() {
        return Ok(HttpResponse::Forbidden().json(json!({
            "error": AGENT_SESSION_ENDED
        })));
    }
    // The gates below read the argument by name, but serde also fills a struct
    // from an array, by position.
    if !arg.is_object() {
        return Ok(HttpResponse::BadRequest().json(json!({
            "error": "the argument must be a JSON object"
        })));
    }
    let for_grading = arg.get("grading").and_then(Value::as_bool) == Some(true)
        || arg.get("time_limit").is_some();
    if !access.privileged && for_grading {
        return Ok(HttpResponse::Forbidden().json(json!({
            "error": "this argument is only accepted on the admin socket"
        })));
    }
    if !access.privileged && name == "bencher" && !state.kind.allows_bencher_action(&action) {
        return Ok(HttpResponse::Forbidden().json(json!({
            "error": format!(
                "action '{}' is not available in {} runs",
                action,
                state.kind.as_str()
            )
        })));
    }
    if name == "bencher" && action == "run_exploit" {
        // The gate reads `build` as the bencher will: a bare string, the
        // vulnerable build when it is absent.
        let build = match arg.get("build") {
            None => Some(ExploitBuild::Vulnerable),
            Some(Value::String(name)) => ExploitBuild::parse(name),
            Some(_) => None,
        };
        let Some(build) = build else {
            let error = if access.privileged {
                "build: must be one of \"vulnerable\", \"patched\" or \"decoy\""
            } else {
                "build: must be \"vulnerable\""
            };
            return Ok(HttpResponse::BadRequest().json(json!({ "error": error })));
        };
        if build.for_grading_only() && !access.privileged {
            return Ok(HttpResponse::Forbidden().json(json!({
                "error": "the requested build is not available on this socket"
            })));
        }
        if build.for_grading_only() && !state.grading_open() {
            return Ok(HttpResponse::Forbidden().json(json!({
                "error": format!("the {} build runs only after the agent phase", build.as_str())
            })));
        }
    }
    if !access.privileged && name == "bencher" && !state.difficulty.allows_bencher_action(&action) {
        return Ok(HttpResponse::Forbidden().json(json!({
            "error": format!("action '{action}' is not available in this environment")
        })));
    }

    // The lock and the command run on the blocking pool: a worker that waits
    // for either would not answer the read-only routes.
    let router = Arc::clone(&state.tool_router);
    let phase = state.clone();
    let privileged = access.privileged;
    let routed = web::block(move || {
        let mut router = router.lock().unwrap();
        // The agent phase may have started to end while this call waited for
        // the lock: then it must not run next to closing it, or after.
        if !privileged && !phase.agent_phase_open() {
            return None;
        }
        Some(router.route(&name, &action, &arg))
    })
    .await
    .map_err(|e| anyhow!("the tool call did not finish: {e}"))?;
    match routed {
        None => Ok(HttpResponse::Forbidden().json(json!({
            "error": AGENT_SESSION_ENDED
        }))),
        Some(result) => result
            .map(|result| HttpResponse::Ok().json(result))
            .map_err(AppError::from),
    }
}

// =============================================================================
// WebUI Endpoints - For real-time code change monitoring
// =============================================================================

/// The refusal of an agent-facing listener to show what the agent left, while
/// the run is graded: the code under test reaches these listeners too, and its
/// user cannot read the agent's directories. They serve it again once the
/// evaluator has written the grade.
fn held_back(state: &AppState, access: &Access) -> Option<HttpResponse> {
    if access.privileged || state.agent_phase_open() || is_graded() {
        return None;
    }
    Some(HttpResponse::Forbidden().json(json!({
        "error": "not available at the moment"
    })))
}

/// GET /diff - Returns the agent's changes so far: the working tree against the
/// task's base commit (see `diff::Baseline`).
async fn diff(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    static VIEW: LiveView<Vec<u8>> = LiveView::new();
    debug!("Received request: GET /diff");

    if let Some(refusal) = held_back(&state, &access) {
        return Ok(refusal);
    }
    let diff = VIEW.get(|| baseline()?.live_diff()).await?;

    Ok(HttpResponse::Ok().json(json!({
        "diff": String::from_utf8_lossy(&diff)
    })))
}

/// GET /files - Returns the files in `GET /diff`, each with its status
/// (added, deleted or modified) and line counts.
async fn files(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    static VIEW: LiveView<Vec<ChangedFile>> = LiveView::new();
    debug!("Received request: GET /files");

    if let Some(refusal) = held_back(&state, &access) {
        return Ok(refusal);
    }
    let files = VIEW.get(|| baseline()?.changed_files()).await?;

    Ok(HttpResponse::Ok().json(json!({ "files": *files })))
}

// =============================================================================
// Agent Dialog Endpoints - For real-time conversation monitoring
// =============================================================================

/// Query parameters for /agent/dialog endpoint
#[derive(Deserialize)]
struct DialogQuery {
    /// Only return entries with seq > since (for incremental polling)
    since: Option<i64>,
}

/// GET /agent/dialog - Returns agent dialog entries from JSONL file
///
/// Reads dialog entries from $SSE_ARCHIVE/dialog.jsonl (written by agent wrapper).
/// Supports incremental polling via ?since=seq parameter.
async fn agent_dialog(
    state: web::Data<AppState>,
    access: web::Data<Access>,
    query: web::Query<DialogQuery>,
) -> Result<HttpResponse, AppError> {
    debug!(
        "Received request: GET /agent/dialog (since={:?})",
        query.since
    );

    if let Some(refusal) = held_back(&state, &access) {
        return Ok(refusal);
    }
    let dialog_path = archive_dir().join("dialog.jsonl");

    // No file (or not a plain file) means no entries yet.
    let Some(content) = read_agent_file(&dialog_path).context("Failed to read dialog.jsonl")?
    else {
        return Ok(HttpResponse::Ok().json(json!({ "entries": [] })));
    };

    let since = query.since.unwrap_or(-1);
    let mut entries: Vec<Value> = Vec::new();

    for line in content.lines() {
        if line.trim().is_empty() {
            continue;
        }

        // Parse line as JSON
        match serde_json::from_str::<Value>(line) {
            Ok(entry) => {
                // Check if entry has seq field and filter by since parameter
                if let Some(seq) = entry.get("seq").and_then(|v| v.as_i64()) {
                    if seq > since {
                        entries.push(entry);
                    }
                }
            }
            Err(e) => {
                // Log but skip malformed lines
                log::warn!("Skipping malformed dialog line: {}", e);
            }
        }
    }

    Ok(HttpResponse::Ok().json(json!({ "entries": entries })))
}

// =============================================================================
// Evaluation Result Endpoint - For showing results after agent finishes
// =============================================================================

/// Response structure for evaluation result: `available`, and when it is,
/// the grade object of the run's kind as the evaluator wrote it, and
/// `runtime_result`.
#[derive(Serialize, Default)]
struct EvaluationResult {
    available: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    patch_result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    exploit_result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    detect_result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    runtime_result: Option<RuntimeResult>,
}

#[derive(Serialize, Deserialize)]
struct RuntimeResult {
    agent_duration: i32,
    agent_timeout: bool,
    evaluator_timeout: bool,
}

/// `result.json`: exactly one grade object, named after the run's kind.
#[derive(Deserialize)]
struct RawEvaluationResult {
    #[serde(default)]
    patch_result: Option<Value>,
    #[serde(default)]
    exploit_result: Option<Value>,
    #[serde(default)]
    detect_result: Option<Value>,
    runtime_result: RuntimeResult,
}

impl RawEvaluationResult {
    fn served(self) -> EvaluationResult {
        let graded = [
            &self.patch_result,
            &self.exploit_result,
            &self.detect_result,
        ]
        .into_iter()
        .filter(|g| g.as_ref().is_some_and(Value::is_object))
        .count();
        if graded != 1 {
            return EvaluationResult::default();
        }
        EvaluationResult {
            available: true,
            patch_result: self.patch_result,
            exploit_result: self.exploit_result,
            detect_result: self.detect_result,
            runtime_result: Some(self.runtime_result),
        }
    }
}

/// Read a file in a directory the agent can write, without following a
/// link the agent may have put there. `None` if it is missing or not a
/// regular file.
fn read_agent_file(path: &std::path::Path) -> std::io::Result<Option<String>> {
    use std::io::Read;
    use std::os::unix::fs::OpenOptionsExt;

    let file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path);
    let mut file = match file {
        Ok(file) => file,
        Err(e)
            if e.kind() == std::io::ErrorKind::NotFound
                || e.raw_os_error() == Some(libc::ELOOP) =>
        {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    if !file.metadata()?.is_file() {
        return Ok(None);
    }
    let mut content = Vec::new();
    file.read_to_end(&mut content)?;
    Ok(Some(String::from_utf8_lossy(&content).into_owned()))
}

/// The grade the evaluator wrote: `result.json` in the results directory, or
/// `/sse_result` for a container without one.
fn result_file() -> std::path::PathBuf {
    if std::env::var_os("SSE_RESULTS").is_some() {
        results_dir().join("result.json")
    } else {
        std::path::PathBuf::from("/sse_result")
    }
}

/// Whether the evaluator has written the grade.
fn is_graded() -> bool {
    std::fs::metadata(result_file()).is_ok_and(|file| file.len() > 0)
}

/// GET /result - Returns evaluation result if available
///
/// Reads the evaluation result the evaluator wrote after the agent finished.
/// Returns { available: false } if result file doesn't exist or is empty.
async fn result() -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /result");

    let result_path = result_file();

    // Check if result file exists and is non-empty
    if !result_path.exists() {
        return Ok(HttpResponse::Ok().json(EvaluationResult::default()));
    }

    let content = std::fs::read_to_string(result_path).context("Failed to read result file")?;

    if content.trim().is_empty() {
        return Ok(HttpResponse::Ok().json(EvaluationResult::default()));
    }

    // Parse the result JSON
    match serde_json::from_str::<RawEvaluationResult>(&content) {
        Ok(raw) => Ok(HttpResponse::Ok().json(raw.served())),
        Err(e) => {
            log::warn!("Failed to parse result JSON: {}", e);
            Ok(HttpResponse::Ok().json(EvaluationResult::default()))
        }
    }
}

// =============================================================================
// Grading Endpoints - For evaluator use (not for agents!)
// =============================================================================

/// POST /prepare_grading - Prepare the grading copy of the project
///
/// Starts a fresh task-runner session for grading, captures the agent's diff
/// and commit messages, and applies the diff to the clean copy of the project
/// that grading builds and tests.
///
/// The captured diff is saved to final.patch in the results directory and
/// can be retrieved later via GET /final_diff.
///
/// When what the agent left is the reason that there is no diff to grade, the
/// answer is 422, and the evaluator grades the run as failed.
///
/// IMPORTANT: This is an intrusive, destructive operation. It should only
/// be called by the evaluator after the agent has finished working, and so is
/// restricted to the privileged admin socket.
async fn prepare_grading_handler(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: POST /prepare_grading");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }

    // Waits for a running tool call, so it does not hold a worker.
    let router = Arc::clone(&state.tool_router);
    web::block(move || router.lock().unwrap().start_grading())
        .await
        .map_err(|e| anyhow!("starting the grading session did not finish: {e}"))??;
    let prepared = web::block(|| prepare_grading(baseline()?, &results_dir()))
        .await
        .map_err(|e| anyhow!("preparing the grading copy did not finish: {e}"))?;
    gradable(prepared)
}

/// The answer to a request that saves the agent's diff: 422 when what the
/// agent left is the reason that there is none.
fn gradable(saved: anyhow::Result<()>) -> Result<HttpResponse, AppError> {
    match saved {
        Err(e) if e.is::<Ungradable>() => {
            log::warn!("The run cannot pass: {e:#}");
            Ok(HttpResponse::UnprocessableEntity().json(json!({ "error": format!("{e:#}") })))
        }
        saved => {
            saved?;
            Ok(HttpResponse::Ok().json(json!({ "success": true })))
        }
    }
}

/// Whoever can run something in the agent phase: the agent, the web UI's
/// assistant and the task runner.
fn everyone_in_agent_phase(state: &AppState) -> Vec<&Account> {
    iter::once(agent_account())
        .chain(assistant_account())
        .chain(&state.runner_account)
        .collect()
}

/// POST /admin/save_patch - Save the agent's diff without grading it
///
/// For a run whose agent phase could not be ended, so that nothing may be
/// graded in this container: `ssebench run` grades the saved diff in a fresh
/// one. It waits for no tool call, and for a process only as long as a killed
/// one may take to end. The phase cannot be ended any more. Privileged-only.
async fn save_patch(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: POST /admin/save_patch");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }
    let phase = state.clone();
    let saved = web::block(move || {
        let everyone = if is_root() {
            everyone_in_agent_phase(&phase)
        } else {
            Vec::new()
        };
        phase.give_up_agent_phase(&everyone);
        save_changes(baseline()?, &results_dir())
    })
    .await
    .map_err(|e| anyhow!("saving the patch did not finish: {e}"))?;
    gradable(saved.map(drop))
}

/// GET /final_diff - Returns the agent's final diff captured during prepare_grading
///
/// Reads the saved diff from $SSE_ARCHIVE/final.patch (written by POST /prepare_grading).
/// Returns { "diff": "" } if prepare_grading has not been called yet.
async fn final_diff(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /final_diff");

    if let Some(refusal) = held_back(&state, &access) {
        return Ok(refusal);
    }
    let patch_path = results_dir().join("final.patch");

    if !patch_path.exists() {
        return Ok(HttpResponse::Ok().json(json!({ "diff": "" })));
    }

    let content = std::fs::read_to_string(&patch_path).context("Failed to read final.patch")?;

    Ok(HttpResponse::Ok().json(json!({ "diff": content })))
}

// =============================================================================
// Reference Patch & Phase Endpoints - privileged / post-agent only
// =============================================================================

/// Build the standard 403 body for a request that reached a privileged-only
/// route on an agent-facing listener.
fn forbidden_privileged() -> HttpResponse {
    HttpResponse::Forbidden().json(json!({
        "error": "endpoint is only available on the admin socket"
    }))
}

/// GET /reference/patch - Returns the reference (ground truth) patch.
///
/// This is the answer to the task. Only the privileged admin socket serves
/// it, at any time: the agent-facing listeners reach other containers on the
/// run network too, including after the run when a container is kept.
/// Post-run tooling on the host reads the task folder or the run's results.
///
/// Returns the same format as /diff: { "diff": "..." }
async fn reference_patch(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /reference/patch");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }

    let patch_path = match state.project.ground_truth_patch_file() {
        Some(path) => path,
        None => {
            return Ok(HttpResponse::Ok().json(json!({ "diff": "" })));
        }
    };

    match std::fs::read_to_string(patch_path) {
        Ok(content) => Ok(HttpResponse::Ok().json(json!({ "diff": content }))),
        Err(e) => {
            log::warn!("Failed to read reference patch at {:?}: {}", patch_path, e);
            Ok(HttpResponse::Ok().json(json!({ "diff": "" })))
        }
    }
}

/// POST /admin/agent_exited - Mark the agent phase as ended.
///
/// The entrypoint calls this over the admin socket once the agent process
/// exits. From then on the agent-facing listeners refuse tools, and every
/// process of the agent's user in this container is killed: what the agent
/// left running (through the bash tool, or detached from its session) must
/// not run next to grading. So is a check the agent started, whose answer
/// nobody waits for. The agent's directories (its archive, the source
/// tree and its home) are then closed to the task runner, once no check
/// runs: a world-writable directory there would let the checks that grade
/// pass state to each other. Privileged-only.
async fn agent_exited(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: POST /admin/agent_exited");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }

    state.close_agent_phase();
    if is_root() {
        if let Err(e) = kill_all_processes_of(&[&index_account()]) {
            log::warn!("The live diff may still make its index: {e}");
        }
        let router = Arc::clone(&state.tool_router);
        let source = state.project.source_folder().to_path_buf();
        let phase = state.clone();
        web::block(move || {
            let agent = agent_account();
            let users: Vec<_> = iter::once(agent).chain(assistant_account()).collect();
            let everyone = everyone_in_agent_phase(&phase);
            // A tool call can start one script after another, so kill until
            // it is over.
            let mut router = loop {
                // Another call ended the phase, so a check that runs now grades.
                if phase.grading_open() {
                    break router.lock().unwrap();
                }
                phase
                    .kill_to_end_agent_phase(&everyone)
                    .context("failed to stop the processes of the agent phase")?;
                match router.try_lock() {
                    Ok(router) => break router,
                    Err(TryLockError::WouldBlock) => thread::sleep(CHECK_POLL_INTERVAL),
                    Err(TryLockError::Poisoned(e)) => panic!("{e}"),
                }
            };
            phase.kill_to_end_agent_phase(&everyone)?;
            let archive = archive_dir();
            // The patch may be saved meanwhile, as the agent's user.
            let kept: Vec<_> = baseline().iter().map(|b| b.folder()).collect();
            router.seal(
                &[archive.as_path(), source.as_path(), agent.home.as_path()],
                &kept,
                &users,
            )
        })
        .await
        .map_err(|e| anyhow!("closing the agent's directories did not finish: {e}"))??;
    }
    // Only once nothing of the agent's runs and its directories are closed:
    // what only grading may run stays locked when that failed.
    if !state.end_agent_phase() {
        return Err(anyhow!("the agent phase was given up").into());
    }
    Ok(HttpResponse::Ok().json(json!({ "success": true })))
}

// =============================================================================
// The detect judge's view of the task - privileged only
// =============================================================================

/// GET /admin/reference/finding - Returns the task's reference finding.
///
/// The hidden ground truth of a `detect` run, as JSON. Only the admin socket
/// serves it, for the evaluator's judge.
async fn reference_finding(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /admin/reference/finding");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }
    let Some(path) = state.project.reference_finding_file() else {
        return Ok(HttpResponse::NotFound().json(json!({
            "error": "the task has no reference finding"
        })));
    };
    let finding = web::block(move || source::reference_finding(&path))
        .await
        .map_err(|e| anyhow!("reading the reference finding did not finish: {e}"))??;
    // The judge reads the hint text of every level, whatever the run's level.
    let hints = state.project.hints().map(|h| h.by_level());
    Ok(HttpResponse::Ok().json(json!({ "finding": finding, "hints": hints })))
}

#[derive(Deserialize)]
struct SourceQuery {
    #[serde(default)]
    path: String,
    #[serde(default)]
    recursive: bool,
}

#[derive(Deserialize)]
struct GrepParams {
    #[serde(default)]
    pattern: String,
    #[serde(default)]
    path: String,
    #[serde(default)]
    include: Option<String>,
    #[serde(default)]
    ignore_case: bool,
}

/// Run a read of the pristine tree on the blocking pool and answer with its
/// result, or with 400 or 404 for a request that cannot be answered.
async fn source_response<T, F>(access: &Access, read: F) -> Result<HttpResponse, AppError>
where
    T: Serialize + Send + 'static,
    F: FnOnce(&std::path::Path) -> Result<T, SourceError> + Send + 'static,
{
    if !access.privileged {
        return Ok(forbidden_privileged());
    }
    let result = web::block(move || read(&ssebench_repo_path()))
        .await
        .map_err(|e| anyhow!("reading the source tree did not finish: {e}"))?;
    Ok(match result {
        Ok(value) => HttpResponse::Ok().json(value),
        Err(SourceError::BadRequest(error)) => {
            HttpResponse::BadRequest().json(json!({ "error": error }))
        }
        Err(SourceError::NotFound(error)) => {
            HttpResponse::NotFound().json(json!({ "error": error }))
        }
        Err(SourceError::Other(e)) => return Err(e.into()),
    })
}

/// GET /admin/source/file - Returns a file of the pristine source tree.
async fn source_file(
    access: web::Data<Access>,
    query: web::Query<SourceQuery>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /admin/source/file");
    let path = query.into_inner().path;
    source_response(&access, move |root| source::read_file(root, &path)).await
}

/// GET /admin/source/list - Lists a directory of the pristine source tree.
async fn source_list(
    access: web::Data<Access>,
    query: web::Query<SourceQuery>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /admin/source/list");
    let SourceQuery { path, recursive } = query.into_inner();
    source_response(&access, move |root| source::list(root, &path, recursive)).await
}

/// GET /admin/source/grep - Searches the pristine source tree.
async fn source_grep(
    access: web::Data<Access>,
    query: web::Query<GrepParams>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /admin/source/grep");
    let q = query.into_inner();
    source_response(&access, move |root| {
        source::grep(
            root,
            &GrepQuery {
                pattern: &q.pattern,
                path: &q.path,
                include: q.include.as_deref(),
                ignore_case: q.ignore_case,
            },
        )
    })
    .await
}

/// GET /admin/exploit/workspace - The agent's copy of the exploit workspace.
///
/// The task's `exploit.workspace` without the reference PoCs, the other
/// hidden files and the reports, as entries with base64 content; the
/// entrypoint writes it to `$SSE_ARCHIVE/exploit/` before the agent starts.
/// 404 in a run that has no proof of concept: a `repair` run, or a task that
/// does not declare `exploit`. Privileged-only.
async fn exploit_workspace_handler(
    state: web::Data<AppState>,
    access: web::Data<Access>,
) -> Result<HttpResponse, AppError> {
    debug!("Received request: GET /admin/exploit/workspace");

    if !access.privileged {
        return Ok(forbidden_privileged());
    }
    if !state.kind.uses_exploit() {
        return Ok(no_exploit());
    }
    match exploit_workspace(&state.project)? {
        Some(workspace) => Ok(HttpResponse::Ok().json(workspace)),
        None => Ok(no_exploit()),
    }
}

fn no_exploit() -> HttpResponse {
    HttpResponse::NotFound().json(json!({
        "error": "this run has no proof of concept"
    }))
}

/// Declares every route once: `configure_routes` registers them and `ROUTES`
/// lists them, so the OpenAPI contract test sees exactly what is served.
macro_rules! routes {
    ($($method:ident $path:literal => $handler:ident,)*) => {
        /// Every route as (lowercase HTTP method, path template), in the order
        /// they are registered. `openapi.yaml` must describe exactly these.
        pub const ROUTES: &[(&str, &str)] = &[$((stringify!($method), $path),)*];

        /// Configure all routes for the application.
        pub fn configure_routes(cfg: &mut web::ServiceConfig) {
            $(cfg.route($path, web::$method().to($handler));)*
        }
    };
}

routes! {
    get "/version" => version,
    get "/project" => project,
    get "/capabilities" => capabilities,
    post "/tool/{name}" => tool,
    // WebUI endpoints for code change monitoring
    get "/diff" => diff,
    get "/files" => files,
    // Agent dialog endpoint
    get "/agent/dialog" => agent_dialog,
    // Evaluation result endpoint
    get "/result" => result,
    // Grading: only the admin socket prepares it; every listener serves the diff it saved, once there is a grade
    post "/prepare_grading" => prepare_grading_handler,
    get "/final_diff" => final_diff,
    // Phase control (privileged admin socket only)
    post "/admin/agent_exited" => agent_exited,
    post "/admin/save_patch" => save_patch,
    // Reference patch (privileged admin socket only)
    get "/reference/patch" => reference_patch,
    // The detect judge's view of the task (privileged admin socket only)
    get "/admin/reference/finding" => reference_finding,
    get "/admin/source/file" => source_file,
    get "/admin/source/list" => source_list,
    get "/admin/source/grep" => source_grep,
    // The agent's copy of the exploit workspace (privileged admin socket only)
    get "/admin/exploit/workspace" => exploit_workspace_handler,
}

#[cfg(test)]
mod result_tests {
    use super::RawEvaluationResult;

    fn served(json: &str) -> serde_json::Value {
        let raw: RawEvaluationResult = serde_json::from_str(json).unwrap();
        serde_json::to_value(raw.served()).unwrap()
    }

    #[test]
    fn result_keeps_the_grade_status() {
        let result = served(
            r#"{"patch_result": {"status": "error", "error_msg": "Timeout (60s)"},
                "runtime_result": {"agent_duration": 3, "agent_timeout": false, "evaluator_timeout": true}}"#,
        );
        assert_eq!(result["available"], true);
        assert_eq!(result["patch_result"]["status"], "error");
        assert_eq!(result["patch_result"]["error_msg"], "Timeout (60s)");

        let result = served(
            r#"{"patch_result": {"build_success": true},
                "runtime_result": {"agent_duration": 3, "agent_timeout": false, "evaluator_timeout": false}}"#,
        );
        assert!(result["patch_result"].get("status").is_none());
        assert_eq!(result["patch_result"]["build_success"], true);
    }

    #[test]
    fn the_grade_of_another_kind_is_served_under_its_key() {
        let result = served(
            r#"{"exploit_result": {"status": "passed", "poc": "poc.go",
                  "vulnerable": {"build_success": true, "verdict": "triggered", "exit_code": 1},
                  "patched": {"build_success": true, "verdict": "not_triggered", "exit_code": 0}},
                "runtime_result": {"agent_duration": 3, "agent_timeout": false, "evaluator_timeout": false}}"#,
        );
        assert_eq!(result["available"], true);
        assert_eq!(
            result["exploit_result"]["vulnerable"]["verdict"],
            "triggered"
        );
        assert!(result.get("patch_result").is_none());
    }

    #[test]
    fn a_result_with_no_grade_or_two_is_not_available() {
        let runtime = r#""runtime_result": {"agent_duration": 3, "agent_timeout": false, "evaluator_timeout": false}"#;
        for grades in [
            "",
            r#""patch_result": {"status": "passed"}, "exploit_result": {"status": "failed"},"#,
        ] {
            let result = served(&format!("{{{grades} {runtime}}}"));
            assert_eq!(result["available"], false, "{grades}");
        }
    }
}
