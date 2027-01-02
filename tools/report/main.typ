#import "kinds.typ": grade-of, kind-of, kind-titles, kinds, setting-of
#import "summary.typ": error-table, many-errors, summary-row, summary-table
#import "task-table.typ": get-short-hash, task-table

#let case_result_json_file = sys.inputs.at(
  "result",
  default: "result.json",
)

#let preset = sys.inputs.at(
  "preset",
  default: "default",
)

// Reference runs apply each task's known fix, so their grades rate the tasks,
// not a model; they are never scored.
// A run with the status `error` was not graded, or its agent failed for want of
// the model, the proxy or the provider's credit: it says nothing about the
// model, so it is listed but never scored.
#let input = json(case_result_json_file)
#let all-results = input.runs
#let model-runs = all-results.filter(r => not r.config.at("reference_run", default: false))
#let reference-runs = all-results.len() - model-runs.len()
#let is-error(r) = grade-of(r).at("status", default: none) == "error"
#let error-runs = model-runs.filter(r => is-error(r))
#let results = model-runs.filter(r => not is-error(r))

#grid(
  columns: (auto, 1fr, auto),
  align: horizon,
  [
    #grid(
      rows: 3,
      row-gutter: 12pt,
      text(size: 20pt, weight: "black")[SSEBench Report],
      datetime.today().display("[month repr:long] [day], [year]"),
      [Prepared by _Cybersecurity Reasoning System \@ B3yond_],
    )
  ],
  [],
  image("b3yond.png", width: 100pt),
)

#line(length: 100%)

#let models = results.map(r => r.config.model).dedup()
#let agents = results.map(r => r.config.agent).dedup()
#let tasks = results.map(r => r.task.id).dedup()

SSEBench is a comprehensive benchmark for evaluating the security capabilities
of language models and agents.
It provides a wide range of vulnerability-related tasks and scenarios
to test the reliability of AI systems in handling security challenges.

This report is automatically generated
by evaluating #(agents.len()) agents (#agents.join(", "))
using #models.len() large language models (#models.join(", "))
over #tasks.len() testcases.
#if input.dataset_versions != ("unknown",) [
  The tasks are of dataset version #input.dataset_versions.join(", ", last: " and ").
]
#if input.left_out.len() > 0 [
  Runs of other dataset versions are left out, since some tasks measure
  something else there:
  #input.left_out.pairs().map(((name, count)) => [#count of #name]).join(", ").
]
#if reference-runs > 0 [
  #reference-runs reference runs, which apply the known fix of each task
  instead of a model's patch, are left out.
]

#if error-runs.len() > 0 [
  #error-runs.len() runs ended in an error and are left out of the scores,
  since nothing shows that the model is the reason:
  #list(..error-runs.map(r => [
    #r.task.id, #r.config.model, #r.config.agent:
    #grade-of(r).at("error_msg", default: none)
  ]))
]

#if model-runs.len() > 0 [
  An agent can cause an error too, so this table has the share of each model and
  agent's runs that ended in one. A share above #(many-errors / 1%)% is marked. Look at
  the runs in "Ended early" first: their containers ended while the agent was
  still working, and nothing shows whether the agent or the machine was the
  reason. The last column counts the runs that failed because what they left
  behind could not be graded while the untouched project could.

  #error-table(model-runs, error-runs)
]

// By the words that the daemon writes for it (judge in sdk/daemon/src/tools/evidence.rs).
#let error-msg(r) = {
  let message = grade-of(r).at("error_msg", default: none)
  if message == none { "" } else { message }
}
#let unreported = results.filter(r => "expected tests were not reported" in error-msg(r))
#if unreported.len() > 0 [
  #unreported.len() runs failed only because tests that the project is known to
  have did not show up in the output of its test run. They count as failed; a
  person can tell from the patch whether it ended the tests early or changed
  them:
  #list(..unreported.map(r => [
    #get-short-hash(r.task.id, preset: preset), #r.config.model, #r.config.agent, run #r.run_id:
    #error-msg(r)
  ]))
]

// The patch scan names what a person should look at; a failed run needs no second look.
#let review-reasons(r) = {
  let scan = r.at("patch_scan", default: none)
  if scan == none { () } else { scan.reasons.filter(reason => reason.level == "review") }
}
#let to-review = results.filter(r => grade-of(r).status == "passed" and review-reasons(r).len() > 0)
#if to-review.len() > 0 [
  #to-review.len() runs passed with a patch that a person should look at.
  The scan that names them has no part in the grade, and an honest fix can have
  the same traits:
  #list(..to-review.map(r => [
    #get-short-hash(r.task.id, preset: preset), #r.config.model, #r.config.agent, run #r.run_id:
    #review-reasons(r).map(reason => reason.rule).dedup().join(", ")
  ]))
]

#if results.any(r => r.at("trials", default: 1) > 1) [
  Every run is included: a task that ran more than once for the same model and
  agent has a row for each run, and each run counts as a sample of its own.
  Percentages are shares of runs.
]

#line(length: 100%)

== Summary

Each task kind has a section, with a row for each model, agent, hint level
and difficulty level, and for a finding its grader, since those settings
change what a run measures.

#let present-kinds = kinds.filter(k => results.any(r => kind-of(r) == k))
// The settings of a kind's rows, in a stable order.
#let settings(subset) = (
  subset
    .map(setting-of)
    .dedup()
    .sorted(key: s => s.map(v => if v == none { "" } else { str(v) }).join("\u{0}"))
)

#for (i, kind) in present-kinds.enumerate() {
  let subset = results.filter(r => kind-of(r) == kind)
  let rows = settings(subset).map(s => summary-row(
    kind,
    s,
    subset.filter(r => setting-of(r) == s),
  ))
  [
    === #kind-titles.at(kind)
    #summary-table(kind, rows.filter(r => r != none), first: i == 0)
  ]
}


#pagebreak()

== Benchmark Results

#for kind in present-kinds {
  let subset = results.filter(r => kind-of(r) == kind)
  for s in settings(subset) {
    let (model, agent, hint-level, difficulty, grader) = s
    let runs = subset.filter(r => setting-of(r) == s)
    let graded-by = if grader == none [] else [, grader #grader]
    [
      === #kind-titles.at(kind): #model, #agent, hint level #hint-level, difficulty #difficulty#graded-by
      #columns(if preset == "anonymous" { 2 } else { 1 })[
        #task-table(kind: kind, results: runs, preset: preset)]
    ]
  }
}
