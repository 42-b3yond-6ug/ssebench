/**
 * The runs the UI shows: those on the backend, and those that only their
 * run directory remembers.
 *
 * A run the backend still has is the live one, with a container to talk to.
 * A finished run whose container is gone is read from its run directory, and
 * is read-only. A run that has both is the live one, and its directory backs
 * it up once the container has stopped.
 */

import { existsSync, realpathSync } from "fs"
import { join } from "path"
import type { DockerContainer } from "../src/types/container"
import {
  gradeStatus,
  listPastRuns,
  pastLabels,
  plainDir,
  pastToContainer,
  readGradeStatus,
  type PastRun,
} from "./pastRuns"
import { listRuns, toContainer, isRunId, type RunnerRun } from "./runner"

/** A run request-supplied ID names */
export interface ResolvedRun {
  /** The run ID */
  id: string
  /** `container` when the backend has the run, `results` when only its directory remains */
  source: "container" | "results"
  status: DockerContainer["status"]
  /** The labels of the container, or those it would have carried */
  labels: Record<string, string>
  /** The run directory, when the labels or the results listing name one */
  resultsDir: string | null
}

function fromLive(run: RunnerRun): ResolvedRun {
  return {
    id: run.run_id,
    source: "container",
    status: toContainer(run).status,
    labels: run.labels,
    resultsDir: plainDir(run.results_dir),
  }
}

function fromPast(run: PastRun): ResolvedRun {
  return {
    id: run.run_id,
    source: "results",
    status: "exited",
    labels: pastLabels(run),
    resultsDir: run.dir,
  }
}

/**
 * The finished runs that a listing of both places found in results/ only. Such
 * a run changes only if its ID is used again, so it need not wait for the CLI,
 * which takes most of a second to answer. Live runs are never in here.
 */
const finished = new Map<string, PastRun>()

/**
 * The run with this ID: on the backend, else in results/. Null for a
 * malformed ID and for a run neither has. A known finished run is answered at
 * once and looked up again behind the answer, for an ID that is used again.
 */
export async function resolveRun(id: string): Promise<ResolvedRun | null> {
  if (!isRunId(id)) return null
  const known = finished.get(id)
  if (known && existsSync(join(known.dir, "summary.json"))) {
    lookUpRun(id).catch((error: unknown) => {
      console.error(`Could not look run ${id} up again:`, error)
    })
    return fromPast(known)
  }
  return lookUpRun(id)
}

async function lookUpRun(id: string): Promise<ResolvedRun | null> {
  const list = await listRuns().catch(() => null)
  const live = list?.runs.find((run) => run.run_id === id)
  if (live) {
    finished.delete(id)
    const run = fromLive(live)
    if (!run.resultsDir) {
      // The backend does not say where the run wrote, but results/ may know
      const past = (await pastRuns()).find((p) => p.run_id === id)
      if (past) {
        run.resultsDir = past.dir
        run.labels = { ...run.labels, "ssebench.results": past.dir }
      }
    }
    return run
  }
  // A host without a working backend can still show finished runs, but cannot
  // tell whether a container has the run too
  const past = (await pastRuns()).find((p) => p.run_id === id)
  if (past && list) finished.set(id, past)
  else finished.delete(id)
  return past ? fromPast(past) : null
}

async function pastRuns(): Promise<PastRun[]> {
  try {
    return await listPastRuns()
  } catch (error) {
    console.error(error instanceof Error ? error.message : error)
    return []
  }
}

/** Whether two paths, which can be links, lead to one directory */
function isSameDir(a: string, b: string): boolean {
  try {
    return realpathSync(a) === realpathSync(b)
  } catch {
    return false
  }
}

/**
 * The grade of a run on the backend. A kept container runs on after the
 * grading: its run has a grade before it has a summary, by which it is among
 * the past runs. The summary counts more, since only it says that the model
 * never answered. A past run in another directory is an earlier run with the
 * same ID.
 */
function gradeOf(
  container: DockerContainer,
  resultsDir: string | null | undefined,
  past: PastRun | undefined
) {
  if (container.status === "running") {
    const dir = plainDir(resultsDir)
    if (!dir) return undefined
    if (!past || !isSameDir(past.dir, dir)) return readGradeStatus(dir)
  }
  return gradeStatus(past?.status ?? null)
}

export interface RunListing {
  containers: DockerContainer[]
  /** Why the backend's runs are missing from the list, when they are */
  runnerError?: string
}

/**
 * Every run: the backend's, newest first, then the finished runs it no
 * longer has. If the backend cannot be reached the finished runs are still
 * listed, with the reason.
 */
export async function listContainers(): Promise<RunListing> {
  const [live, past] = await Promise.all([
    listRuns().then(
      (list) => ({ list }),
      (error: unknown) => ({ error })
    ),
    pastRuns(),
  ])
  const containers: DockerContainer[] = []
  const seen = new Set<string>()
  const pastById = new Map(past.map((run) => [run.run_id, run]))
  if ("list" in live) {
    for (const run of past) finished.set(run.run_id, run)
    for (const run of live.list.runs) {
      finished.delete(run.run_id)
      if (!run.run_id || seen.has(run.run_id)) continue
      seen.add(run.run_id)
      const container = toContainer(run)
      const grade = gradeOf(
        container,
        run.results_dir,
        pastById.get(run.run_id)
      )
      if (grade) container.grade = grade
      containers.push(container)
    }
  }
  for (const run of past) {
    if (seen.has(run.run_id)) continue
    seen.add(run.run_id)
    containers.push(pastToContainer(run))
  }
  if ("error" in live) {
    return {
      containers,
      runnerError:
        live.error instanceof Error ? live.error.message : String(live.error),
    }
  }
  return { containers }
}

/** One run as the UI lists it, or null */
export async function getContainer(
  id: string
): Promise<DockerContainer | null> {
  const { containers } = await listContainers()
  return containers.find((c) => c.id === id) ?? null
}
