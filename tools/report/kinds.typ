// What a run was: its task kind and the settings that change what it measures.
// A summary from before task kinds and hint levels was a repair run at hint
// level 5.

#let kinds = ("repair", "exploit", "detect")
#let kind-titles = (repair: "Repair", exploit: "Exploit", detect: "Detect")
#let result-keys = (
  repair: "patch_result",
  exploit: "exploit_result",
  detect: "detect_result",
)

#let kind-of(r) = r.config.at("task_kind", default: "repair")
#let hint-level-of(r) = r.config.at("hint_level", default: 5)
#let difficulty-of(r) = r.config.at("difficulty", default: 2)

// The grade object of the run's kind; a summary has exactly one.
#let grade-of(r) = r.at(result-keys.at(kind-of(r)), default: (:))

// Why a run ended in an error that does not count against the model, by the words that the CLI writes for it
// (record_results in bench/src/ssebench/runner/runner.py, and the constants in regrade.py beside it).
#let error-reasons = (
  "Ended early": "its container ended while the agent was still working",
  "Patch too large": "is too large to be graded again",
  "No answer": "the model answered no call",
  "Proxy restarted": "the LiteLLM proxy restarted or stopped",
  "No credit": "the account has no credit left",
)
#let error-reason(r) = {
  let message = grade-of(r).at("error_msg", default: none)
  error-reasons.keys().find(reason => error-reasons.at(reason) in if message == none { "" } else { message })
}

// Whether the run is one of those that failed because what it left behind could not be graded.
#let ungradable(r) = {
  let regrade = r.at("regrade", default: none)
  grade-of(r).at("status", default: none) == "failed" and regrade != none and regrade.at("control", default: none) != none
}

// How a detect run's finding was graded, which collect.py works out; none in the other kinds.
#let grader-of(r) = r.at("grader", default: none)

// The settings that a row of the report stands for.
#let setting-of(r) = (
  r.config.model,
  r.config.agent,
  hint-level-of(r),
  difficulty-of(r),
  grader-of(r),
)

#let fmt-percent(numerator, denominator) = {
  if denominator == 0 { "0%" } else {
    str(calc.round(decimal(numerator * 100 / denominator), digits: 1)) + "%"
  }
}

// An amount in US dollars. The spend of a run is none when the proxy did not say.
#let fmt-spend(spend) = if spend == none { [–] } else {
  [\$#calc.round(decimal(spend), digits: 2)]
}

// The spend of a run, with a mark when it is clearly over the run's budget.
#let run-spend(r) = {
  fmt-spend(r.spend)
  if r.at("over_budget", default: false) [ (over budget)]
}

// The average spend of the runs whose spend is known.
#let fmt-avg-spend(results) = {
  let known = results.map(r => r.spend).filter(s => s != none)
  fmt-spend(if known.len() > 0 { known.sum() / known.len() })
}

#let fmt-mean(values, digits: 1) = {
  if values.len() == 0 { "–" } else {
    str(calc.round(decimal(values.sum() / values.len()), digits: digits))
  }
}
