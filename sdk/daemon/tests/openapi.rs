//! Contract test between the daemon and `openapi.yaml`, its hand-written API
//! description. It fails when a route, a method, an access rule, the
//! difficulty gate, the task-kind gate or a response field changes on one side
//! only.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;

use actix_web::http::{Method, StatusCode};
use actix_web::test as actix_test;
use actix_web::{App, web};
use serde_json::Value as Json;
use serde_yaml::Value as Yaml;
use ssebench::api::{Access, AppState, Difficulty, ROUTES, configure_routes};
use ssebench::bench::{BenchCore, HintLevel, TaskKind};
use tempfile::TempDir;

const SPEC: &str = include_str!("../openapi.yaml");
const METHODS: [&str; 5] = ["get", "post", "put", "patch", "delete"];
const ACCESS: [&str; 4] = ["any", "admin", "agent-phase", "not-while-graded"];
const LEVELS: [Difficulty; 5] = [
    Difficulty::FullAssistance,
    Difficulty::NoIntentTest,
    Difficulty::NoFutureTest,
    Difficulty::BuildOnly,
    Difficulty::NoBuild,
];
const REFERENCE_PATCH: &str = "--- a/f\n+++ b/f\n";

fn spec() -> Yaml {
    serde_yaml::from_str(SPEC).expect("openapi.yaml is not valid YAML")
}

struct Operation {
    method: String,
    path: String,
    access: String,
    op: Yaml,
}

impl Operation {
    fn statuses(&self) -> BTreeSet<u16> {
        self.op["responses"]
            .as_mapping()
            .unwrap_or_else(|| panic!("{} {} has no responses", self.method, self.path))
            .keys()
            .map(|k| {
                k.as_str()
                    .and_then(|s| s.parse().ok())
                    .expect("status codes are quoted numbers")
            })
            .collect()
    }

    /// Highest difficulty level that runs each gated action, from `x-difficulty-gate`.
    fn gate(&self) -> Option<(String, BTreeMap<String, u8>)> {
        let gate = self.op.get("x-difficulty-gate")?;
        let tool = gate["tool"]
            .as_str()
            .expect("x-difficulty-gate.tool")
            .to_string();
        let actions = gate["actions"]
            .as_mapping()
            .expect("x-difficulty-gate.actions")
            .iter()
            .map(|(k, v)| {
                let level = v.as_u64().expect("a level from 0 to 4");
                (
                    k.as_str().unwrap().to_string(),
                    u8::try_from(level).unwrap(),
                )
            })
            .collect();
        Some((tool, actions))
    }

    /// A concrete URI: `{name}` becomes the gated tool, or `bash`.
    fn uri(&self) -> String {
        let tool = self.gate().map_or("bash".to_string(), |(tool, _)| tool);
        self.path.replace("{name}", &tool)
    }
}

fn operations(spec: &Yaml) -> Vec<Operation> {
    let mut found = Vec::new();
    for (path, item) in spec["paths"].as_mapping().expect("paths") {
        let path = path.as_str().unwrap();
        for (method, op) in item.as_mapping().unwrap() {
            let method = method.as_str().unwrap();
            if !METHODS.contains(&method) {
                continue;
            }
            let access = op["x-access"]
                .as_str()
                .unwrap_or_else(|| panic!("{method} {path} has no x-access"))
                .to_string();
            found.push(Operation {
                method: method.to_string(),
                path: path.to_string(),
                access,
                op: op.clone(),
            });
        }
    }
    found
}

/// A task with a reference patch and no scripts, so no action has side effects.
fn bench() -> (TempDir, BenchCore) {
    let dir = TempDir::new().unwrap();
    let source = dir.path().join("src");
    fs::create_dir(&source).unwrap();
    // An invalid gitfile makes every git command fail at once, instead of
    // finding a repository that happens to enclose the temporary directory.
    fs::write(source.join(".git"), "not a gitdir\n").unwrap();
    fs::write(dir.path().join("patch.diff"), REFERENCE_PATCH).unwrap();
    let config = format!(
        "id: contract\nproject: contract\nlanguage: c\nsource: {}\n\
         task_description:\n  bug_description: test\nscripts: {{}}\nfiles:\n  patch: patch.diff\n",
        source.display()
    );
    fs::write(dir.path().join("config.yaml"), config).unwrap();
    let core = BenchCore::new(dir.path()).unwrap();
    (dir, core)
}

fn app_state(core: &BenchCore, difficulty: Difficulty) -> AppState {
    AppState::new(core.clone(), difficulty)
}

/// One listener: the agent-facing ones are unprivileged, the admin socket is
/// privileged. Listeners made from clones of one state share its phase.
struct Listener {
    state: AppState,
    privileged: bool,
}

impl Listener {
    async fn call(&self, method: &str, uri: &str) -> (StatusCode, Json) {
        self.call_with(method, uri, &serde_json::json!({})).await
    }

    async fn call_with(&self, method: &str, uri: &str, body: &Json) -> (StatusCode, Json) {
        let app = actix_test::init_service(
            App::new()
                .app_data(web::Data::new(self.state.clone()))
                .app_data(web::Data::new(Access {
                    privileged: self.privileged,
                }))
                .configure(configure_routes),
        )
        .await;
        let method = Method::from_bytes(method.to_uppercase().as_bytes()).unwrap();
        let mut request = actix_test::TestRequest::default()
            .method(method.clone())
            .uri(uri);
        if method == Method::POST {
            request = request.set_json(body);
        }
        let response = actix_test::call_service(&app, request.to_request()).await;
        let status = response.status();
        let body = actix_test::read_body(response).await;
        (status, serde_json::from_slice(&body).unwrap_or(Json::Null))
    }
}

fn listeners(state: &AppState) -> (Listener, Listener) {
    let agent = Listener {
        state: state.clone(),
        privileged: false,
    };
    let admin = Listener {
        state: state.clone(),
        privileged: true,
    };
    (agent, admin)
}

fn resolve<'a>(spec: &'a Yaml, schema: &'a Yaml) -> &'a Yaml {
    // A nullable object is `oneOf` its schema and null; its fields are the schema's.
    if let Some(alternatives) = schema.get("oneOf").and_then(Yaml::as_sequence) {
        if let Some(object) = alternatives
            .iter()
            .find(|a| a.get("type") != Some(&Yaml::from("null")))
        {
            return resolve(spec, object);
        }
    }
    match schema.get("$ref").and_then(Yaml::as_str) {
        Some(reference) => {
            let name = reference
                .strip_prefix("#/components/schemas/")
                .expect("local $ref");
            &spec["components"]["schemas"][name]
        }
        None => schema,
    }
}

/// Every field of `value` must be documented in `schema`, and every required
/// field present, recursively through objects and arrays.
fn check_shape(spec: &Yaml, schema: &Yaml, value: &Json, at: &str, problems: &mut Vec<String>) {
    let schema = resolve(spec, schema);
    match value {
        Json::Object(fields) => {
            let Some(properties) = schema.get("properties").and_then(Yaml::as_mapping) else {
                return;
            };
            for (name, field) in fields {
                match properties.get(name.as_str()) {
                    Some(sub) => check_shape(spec, sub, field, &format!("{at}.{name}"), problems),
                    None => problems.push(format!("{at}.{name} is not documented")),
                }
            }
            for required in schema["required"].as_sequence().into_iter().flatten() {
                let required = required.as_str().unwrap();
                if !fields.contains_key(required) {
                    problems.push(format!("{at}.{required} is required but missing"));
                }
            }
        }
        Json::Array(items) => {
            if let Some(item) = schema.get("items") {
                for (i, value) in items.iter().enumerate() {
                    check_shape(spec, item, value, &format!("{at}[{i}]"), problems);
                }
            }
        }
        _ => {}
    }
}

fn response_schema(op: &Operation, status: StatusCode) -> Option<&Yaml> {
    op.op["responses"][status.as_str()]
        .get("content")
        .map(|content| &content["application/json"]["schema"])
}

#[test]
fn every_route_is_described_and_nothing_else() {
    let described: BTreeSet<(String, String)> = operations(&spec())
        .into_iter()
        .map(|op| (op.method, op.path))
        .collect();
    let served: BTreeSet<(String, String)> = ROUTES
        .iter()
        .map(|(method, path)| (method.to_string(), path.to_string()))
        .collect();
    assert_eq!(ROUTES.len(), served.len(), "a route is registered twice");
    let undocumented: Vec<_> = served.difference(&described).collect();
    let unserved: Vec<_> = described.difference(&served).collect();
    assert!(
        undocumented.is_empty() && unserved.is_empty(),
        "openapi.yaml and the routes in src/api/handlers.rs differ.\n\
         Served but not described: {undocumented:?}\nDescribed but not served: {unserved:?}"
    );
}

#[test]
fn access_rules_are_known_and_document_403() {
    for op in operations(&spec()) {
        assert!(
            ACCESS.contains(&op.access.as_str()),
            "{} {}: unknown x-access {:?}",
            op.method,
            op.path,
            op.access
        );
        let refuses = op.access != "any" || op.gate().is_some();
        assert_eq!(
            op.statuses().contains(&403),
            refuses,
            "{} {}: a 403 response must be documented exactly when an agent-facing listener can refuse it",
            op.method,
            op.path
        );
    }
}

#[actix_web::test]
async fn listeners_enforce_the_documented_access() {
    let spec = spec();
    let (_dir, core) = bench();
    let mut problems = Vec::new();
    for op in operations(&spec) {
        // A fresh state each time: POST /admin/agent_exited must not close later operations.
        let (agent, admin) = listeners(&app_state(&core, Difficulty::FullAssistance));
        let uri = op.uri();
        let (status, body) = agent.call(&op.method, &uri).await;
        let refused = status == StatusCode::FORBIDDEN;
        match op.access.as_str() {
            "any" | "agent-phase" | "not-while-graded" if refused => {
                problems.push(format!("{} {uri}: agent-facing 403", op.method))
            }
            "admin" if !refused => problems.push(format!(
                "{} {uri}: agent-facing {status}, expected 403",
                op.method
            )),
            _ => {}
        }
        if matches!(
            status,
            StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED
        ) {
            problems.push(format!("{} {uri}: agent-facing {status}", op.method));
        }
        if !op.statuses().contains(&status.as_u16()) {
            problems.push(format!("{} {uri}: {status} is not documented", op.method));
        } else if let Some(schema) = response_schema(&op, status) {
            check_shape(
                &spec,
                schema,
                &body,
                &format!("{} {uri} {status}", op.method),
                &mut problems,
            );
        }

        let (status, _) = admin.call(&op.method, &uri).await;
        if status == StatusCode::FORBIDDEN {
            problems.push(format!("{} {uri}: admin socket 403", op.method));
        }
    }
    assert!(
        problems.is_empty(),
        "the daemon and openapi.yaml differ:\n{}",
        problems.join("\n")
    );
}

#[actix_web::test]
async fn the_end_of_the_agent_phase_closes_tools_and_not_the_answer() {
    let spec = spec();
    let (_dir, core) = bench();
    let (agent, admin) = listeners(&app_state(&core, Difficulty::FullAssistance));

    let (status, _) = admin.call("post", "/admin/agent_exited").await;
    assert_eq!(status, StatusCode::OK);

    for op in operations(&spec) {
        // An action that every difficulty level allows, so only the phase refuses it.
        let uri = match op.gate() {
            Some(_) => format!("{}?action=build", op.uri()),
            None => op.uri(),
        };
        let (status, _) = agent.call(&op.method, &uri).await;
        assert_eq!(
            status == StatusCode::FORBIDDEN,
            op.access != "any",
            "{} {} after the agent exits answered {status} on an agent-facing listener",
            op.method,
            op.path
        );
    }
    let (status, body) = admin.call("get", "/reference/patch").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["diff"], REFERENCE_PATCH);
}

/// An older request to end the phase can still finish after that.
#[actix_web::test]
async fn an_agent_phase_that_was_given_up_never_opens_grading() {
    let (_dir, core) = bench();
    let state = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
    let (agent, admin) = listeners(&state);

    // There is no source tree to save a patch of.
    let (status, _) = admin.call("post", "/admin/save_patch").await;
    assert_eq!(status, StatusCode::INTERNAL_SERVER_ERROR);

    let (status, body) = admin.call("post", "/admin/agent_exited").await;
    assert_eq!(status, StatusCode::INTERNAL_SERVER_ERROR, "{body}");
    assert_eq!(
        run_exploit(&state, true, "patched").await,
        StatusCode::FORBIDDEN
    );
    let (status, _) = agent.call("post", "/tool/bencher?action=build").await;
    assert_eq!(status, StatusCode::FORBIDDEN);
}

#[actix_web::test]
async fn agent_facing_listeners_never_run_grading_checks() {
    let (_dir, core) = bench();
    let state = app_state(&core, Difficulty::FullAssistance);
    let app = actix_test::init_service(
        App::new()
            .app_data(web::Data::new(state))
            .app_data(web::Data::new(Access { privileged: false }))
            .configure(configure_routes),
    )
    .await;
    for argument in [
        serde_json::json!({ "grading": true }),
        serde_json::json!({ "time_limit": 60 }),
    ] {
        let request = actix_test::TestRequest::post()
            .uri("/tool/bencher?action=build")
            .set_json(argument)
            .to_request();
        let response = actix_test::call_service(&app, request).await;
        assert_eq!(response.status(), StatusCode::FORBIDDEN);
    }
}

#[actix_web::test]
async fn difficulty_gate_matches_the_description() {
    let spec = spec();
    let gated: Vec<_> = operations(&spec)
        .into_iter()
        .filter(|op| op.gate().is_some())
        .collect();
    assert!(!gated.is_empty(), "no operation has x-difficulty-gate");
    let (_dir, core) = bench();

    for op in gated {
        let (tool, actions) = op.gate().unwrap();
        for level in LEVELS {
            for (action, highest) in &actions {
                // A kind that allows the action, so only the level can refuse it.
                let kind = TaskKind::ALL
                    .into_iter()
                    .find(|kind| kind.allows_bencher_action(action))
                    .expect("some kind allows every action");
                let (agent, admin) = listeners(&app_state(&core, level).with_task_kind(kind));
                let uri = format!("{}?action={action}", op.path.replace("{name}", &tool));
                let (status, _) = agent.call(&op.method, &uri).await;
                let withheld = level as u8 > *highest;
                assert_eq!(
                    status == StatusCode::FORBIDDEN,
                    withheld,
                    "{uri} at difficulty {level:?} on an agent-facing listener answered {status}"
                );
                assert_eq!(
                    level.allows_bencher_action(action),
                    !withheld,
                    "{action} at {level:?}"
                );
                let (status, _) = admin.call(&op.method, &uri).await;
                assert_ne!(
                    status,
                    StatusCode::FORBIDDEN,
                    "{uri} at {level:?} on the admin socket"
                );
            }
        }
    }
}

/// The `bencher` actions that `x-task-kind-gate` withholds in each kind.
fn task_kind_gate(op: &Operation) -> Option<(String, BTreeMap<String, BTreeSet<String>>)> {
    let gate = op.op.get("x-task-kind-gate")?;
    let tool = gate["tool"]
        .as_str()
        .expect("x-task-kind-gate.tool")
        .to_string();
    let withheld = gate["withheld"]
        .as_mapping()
        .expect("x-task-kind-gate.withheld")
        .iter()
        .map(|(kind, actions)| {
            let actions = actions
                .as_sequence()
                .expect("a list of actions")
                .iter()
                .map(|a| a.as_str().unwrap().to_string())
                .collect();
            (kind.as_str().unwrap().to_string(), actions)
        })
        .collect();
    Some((tool, withheld))
}

#[actix_web::test]
async fn task_kind_gate_matches_the_description() {
    let spec = spec();
    let gated: Vec<_> = operations(&spec)
        .into_iter()
        .filter_map(|op| {
            let gate = task_kind_gate(&op)?;
            Some((op, gate))
        })
        .collect();
    assert_eq!(
        gated.len(),
        1,
        "expected one operation with x-task-kind-gate"
    );
    let (_dir, core) = bench();

    for (op, (tool, withheld)) in gated {
        let (_, levels) = op
            .gate()
            .expect("the task-kind gate is on the difficulty-gated operation");
        let described: BTreeSet<&str> = withheld.keys().map(String::as_str).collect();
        let kinds: BTreeSet<&str> = TaskKind::ALL.iter().map(|k| k.as_str()).collect();
        assert_eq!(
            described, kinds,
            "x-task-kind-gate must list every task kind"
        );
        for kind in TaskKind::ALL {
            // Level 0 withholds nothing, so only the kind can refuse an action.
            let state = app_state(&core, Difficulty::FullAssistance).with_task_kind(kind);
            let (agent, admin) = listeners(&state);
            for action in levels.keys() {
                let uri = format!("{}?action={action}", op.path.replace("{name}", &tool));
                let refused = withheld[kind.as_str()].contains(action);
                let (status, _) = agent.call(&op.method, &uri).await;
                assert_eq!(
                    status == StatusCode::FORBIDDEN,
                    refused,
                    "{uri} in a {} run on an agent-facing listener answered {status}",
                    kind.as_str()
                );
                assert_eq!(kind.allows_bencher_action(action), !refused);
                let (status, _) = admin.call(&op.method, &uri).await;
                assert_ne!(
                    status,
                    StatusCode::FORBIDDEN,
                    "{uri} in a {} run on the admin socket",
                    kind.as_str()
                );
            }
        }
    }
}

#[actix_web::test]
async fn the_project_reports_the_task_kind() {
    let (_dir, core) = bench();
    for kind in TaskKind::ALL {
        let (agent, _) =
            listeners(&app_state(&core, Difficulty::NoFutureTest).with_task_kind(kind));
        let (status, body) = agent.call("get", "/project").await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(body["kind"], kind.as_str());
    }
}

#[actix_web::test]
async fn the_reference_finding_is_served_on_the_admin_socket_only() {
    let spec = spec();
    let op = operations(&spec)
        .into_iter()
        .find(|op| op.path == "/admin/reference/finding")
        .expect("GET /admin/reference/finding is described");
    let dir = TempDir::new().unwrap();
    let source = dir.path().join("src");
    fs::create_dir(&source).unwrap();
    fs::create_dir(dir.path().join("reference")).unwrap();
    fs::write(
        dir.path().join("reference/finding.yaml"),
        "cwe: CWE-783\nconfidence: high\nroot_cause: the guard\nentries: []\n",
    )
    .unwrap();
    let config = format!(
        "id: detect\nproject: detect\nlanguage: go\nsource: {}\n\
         task_description:\n  bug_description: test\nscripts: {{}}\nfiles: {{}}\n\
         kinds: [repair, detect]\ndetect:\n  reference: reference/finding.yaml\n",
        source.display()
    );
    fs::write(dir.path().join("config.yaml"), config).unwrap();
    let core = BenchCore::new(dir.path()).unwrap();
    let (agent, admin) =
        listeners(&app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Detect));

    let (status, body) = agent.call("get", "/admin/reference/finding").await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    assert!(!body.to_string().contains("CWE-783"));

    let (status, body) = admin.call("get", "/admin/reference/finding").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["finding"]["cwe"], "CWE-783");
    // A task without a hints file gives the judge none.
    assert!(body["hints"].is_null());
    let mut problems = Vec::new();
    check_shape(
        &spec,
        response_schema(&op, status).unwrap(),
        &body,
        "GET /admin/reference/finding",
        &mut problems,
    );
    assert!(problems.is_empty(), "{problems:?}");

    // A task without one answers 404, on the admin socket too.
    let (_dir, core) = bench();
    let (_, admin) = listeners(&app_state(&core, Difficulty::FullAssistance));
    let (status, _) = admin.call("get", "/admin/reference/finding").await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

/// A task with a hints file, a report and a PoC.
fn hinted_bench() -> (TempDir, BenchCore) {
    let dir = TempDir::new().unwrap();
    let source = dir.path().join("src");
    fs::create_dir(&source).unwrap();
    fs::write(source.join(".git"), "not a gitdir\n").unwrap();
    fs::write(dir.path().join("report.txt"), "the report\n").unwrap();
    fs::write(dir.path().join("poc.bin"), "poc\n").unwrap();
    fs::write(
        dir.path().join("hints.yaml"),
        "class: c\nfile: f\nfunction: fn\nissue: i\n",
    )
    .unwrap();
    let config = format!(
        "id: hinted-task-196\nproject: contract\nlanguage: c\nsource: {}\n\
         task_description:\n  crash_report: [report.txt]\nscripts: {{}}\n\
         files:\n  poc: [poc.bin]\nhints: hints.yaml\n",
        source.display()
    );
    fs::write(dir.path().join("config.yaml"), config).unwrap();
    let core = BenchCore::new(dir.path()).unwrap();
    (dir, core)
}

#[actix_web::test]
async fn the_project_follows_the_hint_level_on_the_agent_facing_listeners() {
    let spec = spec();
    let op = operations(&spec)
        .into_iter()
        .find(|op| op.method == "get" && op.path == "/project")
        .unwrap();
    let (_dir, core) = hinted_bench();
    for level in 0..=5u8 {
        let hint_level = HintLevel::parse(Some(&level.to_string())).unwrap();
        let state = app_state(&core, Difficulty::NoFutureTest)
            .with_hint_level(hint_level)
            .unwrap();
        let (agent, admin) = listeners(&state);
        let (status, body) = agent.call("get", "/project").await;
        assert_eq!(status, StatusCode::OK);
        let mut problems = Vec::new();
        check_shape(
            &spec,
            response_schema(&op, status).unwrap(),
            &body,
            "project",
            &mut problems,
        );
        assert!(problems.is_empty(), "level {level}: {problems:?}");
        assert_eq!(body["hint_level"], level);
        let shown = body.to_string();
        if level < 5 {
            assert!(body["task_description"].is_null(), "level {level}");
            assert_eq!(body["poc"], serde_json::json!([]), "level {level}");
            assert!(!shown.contains("hinted-task-196"), "level {level}: {shown}");
            assert!(!shown.contains("the report"), "level {level}: {shown}");
            assert!(body["id"].as_str().unwrap().starts_with("task-"));
        } else {
            assert_eq!(body["id"], "hinted-task-196");
        }
        let levels = ["c", "f", "fn", "i"];
        let expected = (level > 0).then(|| levels[..usize::from(level.min(4))].join("\n\n"));
        assert_eq!(
            body["hints"].as_str().map(String::from),
            expected,
            "level {level}"
        );

        // The opaque ID stays the same for the run; the grader still gets the real one.
        assert_eq!(agent.call("get", "/project").await.1["id"], body["id"]);
        let (_, full) = admin.call("get", "/project").await;
        assert_eq!(full["id"], "hinted-task-196");
        assert_eq!(full["poc"].as_array().unwrap().len(), 1);
        assert!(full["task_description"]["crash_report"].is_array());
    }
}

#[test]
fn a_task_without_hints_refuses_levels_1_to_4() {
    let (_dir, core) = bench();
    for level in 0..=5u8 {
        let hint_level = HintLevel::parse(Some(&level.to_string())).unwrap();
        let state = app_state(&core, Difficulty::NoFutureTest).with_hint_level(hint_level);
        assert_eq!(state.is_ok(), level == 0 || level == 5, "level {level}");
    }
}

async fn run_exploit(state: &AppState, privileged: bool, build: &str) -> StatusCode {
    let app = actix_test::init_service(
        App::new()
            .app_data(web::Data::new(state.clone()))
            .app_data(web::Data::new(Access { privileged }))
            .configure(configure_routes),
    )
    .await;
    let request = actix_test::TestRequest::post()
        .uri("/tool/bencher?action=run_exploit")
        .set_json(serde_json::json!({ "poc": "ZXhpdCAx", "build": build }))
        .to_request();
    actix_test::call_service(&app, request).await.status()
}

async fn run_exploit_with(
    state: &AppState,
    privileged: bool,
    build: serde_json::Value,
) -> StatusCode {
    let app = actix_test::init_service(
        App::new()
            .app_data(web::Data::new(state.clone()))
            .app_data(web::Data::new(Access { privileged }))
            .configure(configure_routes),
    )
    .await;
    let request = actix_test::TestRequest::post()
        .uri("/tool/bencher?action=run_exploit")
        .set_json(serde_json::json!({ "poc": "ZXhpdCAx", "build": build }))
        .to_request();
    actix_test::call_service(&app, request).await.status()
}

#[actix_web::test]
async fn a_build_that_is_not_a_bare_name_is_refused_before_it_reaches_the_bencher() {
    let (_dir, core) = bench();
    let state = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
    for privileged in [false, true] {
        for build in [
            serde_json::json!({ "patched": null }),
            serde_json::json!({ "decoy": null }),
            serde_json::json!(["patched"]),
            serde_json::json!(1),
            serde_json::json!("Patched"),
        ] {
            assert_eq!(
                run_exploit_with(&state, privileged, build.clone()).await,
                StatusCode::BAD_REQUEST,
                "{build} (privileged: {privileged})"
            );
        }
    }
}

/// Serde fills a struct from an array too, by position, so the gates, which
/// read the argument by name, would not see what the tool gets.
#[actix_web::test]
async fn an_argument_that_is_not_an_object_never_reaches_a_tool() {
    let (_dir, core) = bench();
    for kind in TaskKind::ALL {
        let (agent, admin) =
            listeners(&app_state(&core, Difficulty::FullAssistance).with_task_kind(kind));
        for listener in [&agent, &admin] {
            for (uri, body) in [
                (
                    "/tool/bencher?action=run_exploit",
                    serde_json::json!(["ZXhpdCAx", "patched", true]),
                ),
                (
                    "/tool/bencher?action=run_exploit",
                    serde_json::json!(["ZXhpdCAx", "decoy", true]),
                ),
                ("/tool/bencher?action=build", serde_json::json!([true])),
                (
                    "/tool/bencher?action=function_test",
                    serde_json::json!([true]),
                ),
                (
                    "/tool/bencher?action=intent_test",
                    serde_json::json!([true]),
                ),
                ("/tool/bencher?action=run_poc", serde_json::json!([null, 0])),
                ("/tool/bencher?action=build", serde_json::json!(null)),
                ("/tool/bencher?action=build", serde_json::json!("grading")),
                ("/tool/bash?action=execute", serde_json::json!(["id"])),
            ] {
                let (status, _) = listener.call_with("post", uri, &body).await;
                assert_eq!(
                    status,
                    StatusCode::BAD_REQUEST,
                    "{uri} with {body} in a {} run (privileged: {})",
                    kind.as_str(),
                    listener.privileged
                );
            }
        }
    }
}

#[actix_web::test]
async fn the_judge_reads_every_hint_level_whatever_the_runs() {
    let dir = TempDir::new().unwrap();
    let source = dir.path().join("src");
    fs::create_dir(&source).unwrap();
    fs::write(source.join(".git"), "not a gitdir\n").unwrap();
    fs::write(
        dir.path().join("finding.yaml"),
        "cwe: CWE-783\nconfidence: high\nroot_cause: the guard\nentries: []\n",
    )
    .unwrap();
    fs::write(
        dir.path().join("hints.yaml"),
        "class: c\nfile: f\nfunction: fn\nissue: |\n  i\n",
    )
    .unwrap();
    let config = format!(
        "id: judged\nproject: judged\nlanguage: go\nsource: {}\n\
         task_description:\n  bug_description: test\nscripts: {{}}\nfiles: {{}}\n\
         kinds: [repair, detect]\ndetect:\n  reference: finding.yaml\nhints: hints.yaml\n",
        source.display()
    );
    fs::write(dir.path().join("config.yaml"), config).unwrap();
    let core = BenchCore::new(dir.path()).unwrap();
    let state = app_state(&core, Difficulty::NoFutureTest)
        .with_task_kind(TaskKind::Detect)
        .with_hint_level(HintLevel::NONE)
        .unwrap();
    let (agent, admin) = listeners(&state);

    let (status, body) = admin.call("get", "/admin/reference/finding").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body["hints"],
        serde_json::json!({"1": "c", "2": "f", "3": "fn", "4": "i"})
    );
    let (status, body) = agent.call("get", "/admin/reference/finding").await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    assert!(body.get("hints").is_none());
}

/// The `error` of an agent-facing tool call with `body`.
async fn agent_tool_error(state: &AppState, uri: &str, body: serde_json::Value) -> String {
    let app = actix_test::init_service(
        App::new()
            .app_data(web::Data::new(state.clone()))
            .app_data(web::Data::new(Access { privileged: false }))
            .configure(configure_routes),
    )
    .await;
    let request = actix_test::TestRequest::post()
        .uri(uri)
        .set_json(body)
        .to_request();
    let body: Json =
        actix_test::read_body_json(actix_test::call_service(&app, request).await).await;
    body["error"].as_str().unwrap_or_default().to_owned()
}

#[actix_web::test]
async fn agent_facing_refusals_name_nothing_of_the_evaluation() {
    // The agent reads these, so they must read as plain service errors.
    const EVALUATION_WORDS: [&str; 9] = [
        "grad",
        "scor",
        "decoy",
        "patched",
        "reference",
        "hidden",
        "difficulty",
        "agent phase",
        "benchmark",
    ];
    let (_dir, core) = bench();
    let mut errors = Vec::new();
    let exploit = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
    for build in ["patched", "decoy", "unknown"] {
        let body = serde_json::json!({ "poc": "ZXhpdCAx", "build": build });
        errors.push(agent_tool_error(&exploit, "/tool/bencher?action=run_exploit", body).await);
    }
    let any = app_state(&core, Difficulty::FullAssistance);
    let grading = serde_json::json!({ "grading": true });
    errors.push(agent_tool_error(&any, "/tool/bencher?action=build", grading).await);
    let withheld = app_state(&core, Difficulty::NoBuild);
    errors.push(
        agent_tool_error(
            &withheld,
            "/tool/bencher?action=build",
            serde_json::json!({}),
        )
        .await,
    );
    let kind = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
    errors
        .push(agent_tool_error(&kind, "/tool/bencher?action=run_poc", serde_json::json!({})).await);
    any.end_agent_phase();
    errors.push(agent_tool_error(&any, "/tool/bencher?action=build", serde_json::json!({})).await);

    for error in &errors {
        assert!(!error.is_empty(), "a refusal without an error: {errors:?}");
        let lower = error.to_lowercase();
        for word in EVALUATION_WORDS {
            assert!(!lower.contains(word), "{error:?} names {word:?}");
        }
    }
}

#[actix_web::test]
async fn the_patched_build_is_run_for_grading_alone() {
    let (_dir, core) = bench();
    for build in ["patched", "decoy"] {
        for kind in TaskKind::ALL {
            for level in LEVELS {
                let state = app_state(&core, level).with_task_kind(kind);
                assert_eq!(
                    run_exploit(&state, false, build).await,
                    StatusCode::FORBIDDEN,
                    "{build} in {kind:?} at {level:?}"
                );
            }
        }
        let state = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
        assert_eq!(
            run_exploit(&state, true, build).await,
            StatusCode::FORBIDDEN,
            "{build} on the admin socket during the agent phase"
        );
    }
    let state = app_state(&core, Difficulty::FullAssistance).with_task_kind(TaskKind::Exploit);
    // The vulnerable build is the agent's; this task has no exploit section,
    // so the action itself fails.
    assert_eq!(
        run_exploit(&state, false, "vulnerable").await,
        StatusCode::INTERNAL_SERVER_ERROR
    );
    state.end_agent_phase();
    assert_eq!(
        run_exploit(&state, true, "patched").await,
        StatusCode::INTERNAL_SERVER_ERROR,
        "after the agent phase the admin socket runs it"
    );
}
