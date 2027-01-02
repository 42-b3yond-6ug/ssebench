/**
 * Where the assistant finds the reference patch in the run's container: in
 * its home, which only it and root can read. A message that names the file
 * makes the server put it there, or refuse the message. See
 * server/assistantPatch.ts.
 */
export const ASSISTANT_PATCH_FILE = "/home/sse-assistant/reference.patch"
