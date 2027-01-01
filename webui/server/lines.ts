import { closeSync, mkdtempSync, openSync, readSync, rmSync } from "fs"
import { tmpdir } from "os"
import { join } from "path"

/**
 * The lines of a process's output that are not empty.
 *
 * A chunk can end inside a line, or inside a character.
 */
export async function* readLines(
  stream: AsyncIterable<Uint8Array>
): AsyncGenerator<string> {
  const decoder = new TextDecoder()
  let unfinished = ""
  for await (const chunk of stream) {
    const lines = (unfinished + decoder.decode(chunk, { stream: true })).split(
      "\n"
    )
    unfinished = lines.pop()!
    for (const line of lines) if (line.trim()) yield line
  }
  unfinished += decoder.decode()
  if (unfinished.trim()) yield unfinished
}

const POLL_MS = 200

/**
 * A file that takes a process's output, open for writing at its end, for a
 * process that may outlive this one: a pipe would break with its reader. The
 * file has no name any more, so nothing is left once both have closed it.
 */
export function openOutput(): number {
  const dir = mkdtempSync(join(tmpdir(), "ssebench-launch-"))
  try {
    return openSync(join(dir, "output"), "a+", 0o600)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

/** What is written to the file until `isOver`, which closes it */
export async function* followOutput(
  fd: number,
  isOver: () => boolean
): AsyncGenerator<Uint8Array> {
  let position = 0
  try {
    while (true) {
      // Asked before reading, so nothing written until then is missed
      const over = isOver()
      const buffer = new Uint8Array(64 * 1024)
      const size = readSync(fd, buffer, 0, buffer.length, position)
      position += size
      if (size > 0) {
        yield buffer.subarray(0, size)
        // A process that prints without a pause must not hold up the server
        await Bun.sleep(0)
      } else if (over) return
      else await Bun.sleep(POLL_MS)
    }
  } finally {
    closeSync(fd)
  }
}
