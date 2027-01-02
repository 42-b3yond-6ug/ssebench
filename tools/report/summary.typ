#import "kinds.typ": error-reason, error-reasons, fmt-avg-spend, fmt-mean, fmt-percent, grade-of, ungradable

#let c-header = gray.lighten(40%)

// --- Cell Components ---

#let cell-model(model, icon: auto) = {
  let _icon = if icon == auto {
    if model.starts-with("claude") {
      image("icons/claude.svg")
    } else if model.starts-with("gpt") {
      image("icons/openai.svg")
    } else {
      [u]
    }
  } else {
    [u]
  }

  table.cell[#box(_icon) #model]
}

// The columns of each kind after those every kind has.
#let kind-headers = (
  repair: ("Build", "PoC", "Func", "Intent"),
  exploit: ("Triggered", "Not on the fix"),
  detect: (
    "Grader",
    "Score",
    "Exact / close / partial / miss",
    "Location",
    "Root cause",
    "Trigger",
    "Judge spend",
  ),
)

// The first table carries the footnote; the others refer to it.
#let spend-note = [The reported "spend" values are estimates derived from usage metrics exposed by our LLM proxy, and should not be interpreted as exact billing records. Commercial LLM providers apply their own server-side caching and other optimizations that can reduce the actually billed usage relative to the nominal token consumption seen at the proxy, but detailed information about cache hits and final charges is only available via the providers' raw billing and usage APIs, which we do not query in this report.]

// --- Main Report Function ---

#let summary-table(kind, rows, first: true) = {
  let spend = if first [Spend #footnote(spend-note) <spend-note>] else [Spend #footnote(<spend-note>)]
  let headers = (
    "Model",
    "Agent",
    "Hints",
    "Level",
    spend,
    "Time",
    "Passed",
    ..kind-headers.at(kind),
  ).map(t => table.cell(fill: c-header)[*#t*])

  table(
    columns: headers.len(),
    align: (col, row) => (
      (if row != 0 and col == 0 { left } else { center }) + horizon
    ),
    ..headers,
    ..rows.flatten(),
  )
}

// The share of a model and agent's runs that may end in errors before the report marks it.
#let many-errors = 10%

// How many of each model and agent's runs ended in an error, and why. An agent can cause some of the errors, so a
// high rate is marked.
#let error-table(runs, error-runs) = {
  let reasons = error-reasons.keys()
  let headers = ("Model", "Agent", "Runs", "Errors", "Error rate", ..reasons, "Other", "Failed: not gradable")
  set text(size: 8pt)
  table(
    columns: (auto, auto) + (1fr,) * (headers.len() - 2),
    align: (col, row) => (if row != 0 and col == 0 { left } else { center }) + horizon,
    ..headers.map(t => table.cell(fill: c-header)[*#t*]),
    ..for (model, agent) in runs.map(r => (r.config.model, r.config.agent)).dedup().sorted() {
      let of(rs) = rs.filter(r => (r.config.model, r.config.agent) == (model, agent))
      let (total, found) = (of(runs).len(), of(error-runs).map(error-reason))
      let marked(n) = if n > 1 and n / total > many-errors / 100% { red.lighten(70%) }
      let count(reason) = found.filter(f => f == reason).len()
      (
        cell-model(model),
        agent,
        [#total],
        [#found.len()],
        table.cell(fill: marked(found.len()))[#fmt-percent(found.len(), total)],
        ..(..reasons, none).map(reason => table.cell(
          fill: if reason == "Ended early" { marked(count(reason)) },
        )[#count(reason)]),
        [#of(runs).filter(ungradable).len()],
      )
    },
  )
}

#let repair-cells(results) = {
  let count = results.len()
  let count-true(pred) = results.filter(pred).len()
  let pr(r) = grade-of(r)
  // A run without a PoC result (not graded, or its build failed) stopped none.
  (
    count-true(r => pr(r).at("build_success", default: none) == true),
    count-true(r => (
      pr(r).at("pov_total", default: none) != none
        and pr(r).pov_passed == pr(r).pov_total
    )),
    count-true(r => pr(r).at("func_test_success", default: none) == true),
    count-true(r => pr(r).at("intent_test_success", default: none) == true),
  ).map(n => [*#fmt-percent(n, count)*])
}

#let verdict(grade, build) = {
  let run = grade.at(build, default: none)
  if run == none { none } else { run.at("verdict", default: none) }
}

#let exploit-cells(results) = {
  let count = results.len()
  let count-true(pred) = results.filter(pred).len()
  (
    count-true(r => verdict(grade-of(r), "vulnerable") == "triggered"),
    count-true(r => verdict(grade-of(r), "patched") == "not_triggered"),
  ).map(n => [*#fmt-percent(n, count)*])
}

#let detect-cells(results) = {
  let grades = results.map(grade-of)
  let scores = grades.map(g => g.at("score", default: none)).filter(s => (
    s != none
  ))
  let band-count(band) = grades.filter(g => g.at("band", default: none) == band).len()
  let bands = ("exact", "close", "partial", "miss").map(b => str(band-count(b)))
  let levels = grades.map(g => g.at("levels", default: none)).filter(l => (
    l != none
  ))
  let level(name) = fmt-mean(levels.map(l => l.at(name, default: 0)))
  let judge-spend = results.map(r => r.at("judge_spend", default: 0)).sum()
  (
    fmt-mean(scores),
    bands.join(" / "),
    level("location"),
    level("root_cause"),
    level("trigger"),
    [\$#calc.round(decimal(judge-spend), digits: 2)],
  )
}

#let summary-row(kind, setting, results) = {
  if results == none or results.len() == 0 {
    return
  }
  let (model, agent, hint-level, difficulty, grader) = setting

  let count = results.len()
  let avg-time = results.map(r => r.runtime_result.agent_duration).sum() / count
  let passed = results.filter(r => grade-of(r).at("status", default: none) == "passed").len()

  let cells = if kind == "repair" {
    repair-cells(results)
  } else if kind == "exploit" {
    exploit-cells(results)
  } else {
    (grader, ..detect-cells(results))
  }

  (
    cell-model(model),
    agent,
    str(hint-level),
    str(difficulty),
    fmt-avg-spend(results),
    [#calc.round(decimal(avg-time / 60), digits: 1) min],
    [*#fmt-percent(passed, count)*],
    ..cells,
  ).map(t => table.cell(fill: auto)[#t])
}
