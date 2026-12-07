#import "@preview/digestify:0.1.0": *
#import "kinds.typ": fmt-mean, grade-of, grader-of

// --- Constants & Styling ---
#let c-pass = rgb("e6ffe6") // Light Green
#let c-fail = rgb("ffe6e6") // Light Red
#let c-gray = luma(230)
#let c-header = gray.lighten(40%)

// --- Helper Functions ---

#let get-short-hash(task-id, preset: "default") = {
  if preset == "anonymous" {
    let h = bytes-to-hex(sha1(bytes(task-id)))
    h.slice(0, 6)
  } else {
    task-id
  }
}

#let fmt-percent(numerator, denominator) = {
  if denominator == 0 { "0%" } else {
    str(calc.round(decimal(numerator * 100 / denominator), digits: 1)) + "%"
  }
}

// --- Cell Components ---

#let cell-model(model, icon: auto) = {
  let _icon = if icon == auto {
    if model.starts-with("claude") {
      image("icons/claude.svg")
    } else {
      [u]
    }
  } else {
    [u]
  }

  table.cell[#box(_icon) #model]
}

// A task that ran more than once for this model and agent has a row for each
// run, numbered from the earliest.
#let cell-id(result, preset: "default") = {
  let id = get-short-hash(result.task.id, preset: preset)
  if result.at("trials", default: 1) > 1 {
    [#id #text(fill: gray)[\##result.trial]]
  } else { id }
}

#let cell-status(condition, label: auto) = {
  let (bg, text-content) = if condition == true {
    (c-pass, "Pass")
  } else if condition == false {
    (c-fail, "Fail")
  } else {
    (c-gray, "N/A")
  }

  // Override text if a specific label is provided
  if label != auto { text-content = label }

  table.cell(fill: bg, inset: 4pt)[#text-content]
}

#let cell-time(result) = {
  let stats = result.runtime_result
  let mins = calc.ceil(duration(seconds: stats.agent_duration).minutes())
  let is-timeout = stats.at("agent_timeout", default: false)

  if is-timeout {
    table.cell(fill: c-fail)[_timeout_]
  } else {
    table.cell[#mins\m]
  }
}

#let cell-pov(pr) = {
  cell-status(
    if pr.pov_passed != none { pr.pov_passed == pr.pov_total } else {
      none
    },
    label: if pr.pov_passed != none {
      [#pr.pov_passed / #pr.pov_total]
    } else { auto },
  )
}

#let repair-table(results: (), preset: "default") = {
  set text(size: 8pt)

  if results == none or results.len() == 0 {
    return
  }

  // 1. Calculate Statistics for Footer
  let count = results.len()
  let avg-time = results.map(r => r.runtime_result.agent_duration).sum() / count
  let avg-spend = results.map(r => r.spend).sum() / count

  let count-true(pred) = results.filter(pred).len()

  let pct-build = count-true(r => grade-of(r).build_success == true)
  // A run without a PoC result (not graded, or its build failed) stopped none.
  let pct-poc = count-true(r => (
    grade-of(r).pov_total != none
      and grade-of(r).pov_passed == grade-of(r).pov_total
  ))
  let pct-func = count-true(r => grade-of(r).func_test_success == true)
  let pct-intent = count-true(r => (
    grade-of(r).intent_test_success == true
  ))

  // 2. Define Headers and Footer
  let headers = (
    "ID",
    "Spend",
    "Time",
    "Build",
    "PoC",
    "Func",
    "Intent",
  ).map(t => table.cell(fill: c-header)[*#t*])

  let footer = (
    [*Avg*],
    [\$#calc.round(decimal(avg-spend), digits: 2)],
    [#calc.round(decimal(avg-time / 60), digits: 1)\m],
    [*#fmt-percent(pct-build, count)*],
    [*#fmt-percent(pct-poc, count)*],
    [*#fmt-percent(pct-func, count)*],
    [*#fmt-percent(pct-intent, count)*],
  ).map(t => table.cell(fill: c-header)[#t])

  // 3. Render Table
  table(
    columns: 7,
    align: center + horizon,

    table.header(..headers),

    // Map rows
    ..results
      .map(r => {
        let pr = grade-of(r)
        (
          cell-id(r, preset: preset),
          [\$#calc.round(decimal(r.spend), digits: 2)],
          cell-time(r),
          cell-status(pr.build_success),
          cell-pov(pr),
          cell-status(pr.func_test_success),
          cell-status(pr.intent_test_success),
        )
      })
      .flatten(),

    table.footer(..footer),
  )
}

#let cell-grade(result) = {
  let status = grade-of(result).at("status", default: none)
  cell-status(
    if status == "passed" { true } else if status == "failed" { false } else {
      none
    },
    label: if status == none { auto } else { status },
  )
}

// One build of an exploit grade: green when it gave the verdict a passing PoC needs.
#let cell-build(grade, build, wanted) = {
  let run = grade.at(build, default: none)
  if run == none {
    cell-status(none, label: "not run")
  } else if not run.build_success {
    cell-status(false, label: "build failed")
  } else {
    let verdict = run.at("verdict", default: none)
    cell-status(verdict == wanted, label: if verdict == none { "–" } else {
      verdict.replace("_", " ")
    })
  }
}

// The columns every kind's table starts and ends with, and its footer.
#let kind-table(results, preset, headers, row, footer) = {
  set text(size: 8pt)

  if results == none or results.len() == 0 {
    return
  }

  let count = results.len()
  let avg-time = results.map(r => r.runtime_result.agent_duration).sum() / count
  let avg-spend = results.map(r => r.spend).sum() / count
  let passed = results.filter(r => grade-of(r).at("status", default: none) == "passed").len()
  let all-headers = ("ID", "Spend", "Time", ..headers, "Grade")

  table(
    columns: all-headers.len(),
    align: center + horizon,
    table.header(..all-headers.map(t => table.cell(fill: c-header)[*#t*])),
    ..results
      .map(r => (
        cell-id(r, preset: preset),
        [\$#calc.round(decimal(r.spend), digits: 2)],
        cell-time(r),
        ..row(r),
        cell-grade(r),
      ))
      .flatten(),
    table.footer(..(
      [*Avg*],
      [\$#calc.round(decimal(avg-spend), digits: 2)],
      [#calc.round(decimal(avg-time / 60), digits: 1)\m],
      ..footer(results),
      [*#fmt-percent(passed, count)*],
    ).map(t => table.cell(fill: c-header)[#t])),
  )
}

#let exploit-table(results: (), preset: "default") = kind-table(
  results,
  preset,
  ("Vulnerable", "Patched"),
  r => (
    cell-build(grade-of(r), "vulnerable", "triggered"),
    cell-build(grade-of(r), "patched", "not_triggered"),
  ),
  results => {
    let count-verdict(build, wanted) = results
      .filter(r => {
        let run = grade-of(r).at(build, default: none)
        run != none and run.at("verdict", default: none) == wanted
      })
      .len()
    (
      [*#fmt-percent(count-verdict("vulnerable", "triggered"), results.len())*],
      [*#fmt-percent(count-verdict("patched", "not_triggered"), results.len())*],
    )
  },
)

#let detect-table(results: (), preset: "default") = kind-table(
  results,
  preset,
  ("Score", "Band", "Loc.", "Root", "Trig."),
  r => {
    let g = grade-of(r)
    let score = g.at("score", default: none)
    let band = g.at("band", default: none)
    let levels = g.at("levels", default: none)
    let level(name) = if levels == none { "–" } else {
      str(levels.at(name, default: "–"))
    }
    (
      if score == none { "–" } else { str(score) },
      if band == none { "–" } else { band },
      level("location"),
      level("root_cause"),
      level("trigger"),
    )
  },
  results => {
    let grades = results.map(grade-of)
    let scores = grades.map(g => g.at("score", default: none)).filter(s => (
      s != none
    ))
    let levels = grades.map(g => g.at("levels", default: none)).filter(l => (
      l != none
    ))
    let level(name) = fmt-mean(levels.map(l => l.at(name, default: 0)))
    (
      fmt-mean(scores),
      "",
      level("location"),
      level("root_cause"),
      level("trigger"),
    )
  },
)

// A run graded by the vulngym grader: how far each scored location is from the reference entry that matched, or else
// from the first one.
#let location-match-table(results: (), preset: "default") = kind-table(
  results,
  preset,
  ("Entry point", "Root cause"),
  r => {
    let report = grade-of(r).at("vulngym", default: none)
    let entries = if report == none { () } else { report.at("entries", default: none) }
    if entries == none or entries.len() == 0 {
      return ("–", "–")
    }
    let matched = entries.filter(e => e.matched)
    let entry = if matched.len() > 0 { matched.first() } else { entries.first() }
    let delta(end) = {
      let d = entry.at(end).delta
      if d == none { "other file" } else if d > 0 { "+" + str(d) } else { str(d) }
    }
    (delta("entry_point"), delta("critical_operation"))
  },
  results => ("", ""),
)

#let task-table(kind: "repair", results: (), preset: "default") = {
  if kind == "repair" {
    repair-table(results: results, preset: preset)
  } else if kind == "exploit" {
    exploit-table(results: results, preset: preset)
  } else if results.all(r => grader-of(r) != none and grader-of(r).starts-with("vulngym")) {
    location-match-table(results: results, preset: preset)
  } else {
    detect-table(results: results, preset: preset)
  }
}
