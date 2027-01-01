/**
 * The lines of a process's output that are not empty.
 *
 * A chunk can end inside a line, or inside a character.
 */
export async function* readLines(
  stream: ReadableStream<Uint8Array>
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
