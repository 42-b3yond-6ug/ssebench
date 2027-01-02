---
outline: deep
---

# Security model

Whoever can use the web UI can launch runs that spend your model keys, read the
logs and reference patches of SSEBench containers, stop and remove them, and open
a shell inside them. Treat access to the web UI like access to those containers and to
the `.env` of the checkout it runs from.

The server enforces the rules below. With its defaults, only a process on the
same machine can reach it, and only through a loopback address.

| Rule | Default | Setting |
|---|---|---|
| Listens only on the loopback interface | `127.0.0.1` | `SSEBENCH_WEBUI_HOST` |
| Without a token, refuses requests for any host name that is not loopback | on | `SSEBENCH_WEBUI_TOKEN` |
| Requires a token on any other address | the server does not start without one | `SSEBENCH_WEBUI_TOKEN` |
| Refuses requests and WebSocket handshakes from other origins | on | `SSEBENCH_WEBUI_CORS_ORIGINS` |
| Allows a shell in a container | on | `SSEBENCH_WEBUI_TERMINAL` |
| Only shows runs; no launch, stop, remove, shell or assistant | off | `SSEBENCH_WEBUI_HOSTED` |

The variables are listed in [Environment variables](/reference/environment#web-ui).
`webui/README.md` in the repository has the same reference next to the code.

## What the server can do

The server runs as the user that started it, and:

- starts `ssebench run` (`uv run ssebench` unless `SSEBENCH_CLI` says otherwise)
  for a launch, with the environment of the server. The run uses the proxy and
  provider keys of the checkout. A model, agent or local task that the server
  does not list is refused, and every value is passed as an argument, never
  through a shell;
- runs `ssebench runs` for a run's listing, logs, stop, remove, address and
  shell. The backend behind it acts only on runs with the label
  `ssebench.webui`, and the server passes only run IDs (1 to 64 letters, digits,
  `.`, `_` and `-`, starting with a letter or digit), so a request cannot name
  anything but a run or inject a command. The server itself never runs `docker`;
- talks to the daemon in a container at the address the backend gives, to read
  the dialog, the diff and the grade. It reads the reference patch on the host,
  from the run directory or the task's folder in the local dataset;
- reads the run directories under `results/`, for finished runs. It reads plain
  files only, and does not follow a link, since the agent can write to
  `archive/`.

The label is the limit of what the server acts on. Every run with it is visible
and can be stopped, whoever started it.

## Address

The API server and the Vite development servers listen on `127.0.0.1` unless
`SSEBENCH_WEBUI_HOST` names another address. The variable is not called `HOST`,
because zsh sets `HOST` to the machine's name, and that would have exposed the
server on the network without anyone asking.

To use the web UI from another machine, forward its port over SSH:

```sh
ssh -L 3001:127.0.0.1:3001 user@server
```

The loopback address keeps other machines out, but not other users of the same
machine, who can call the API as well. On a shared host, set a token too. The
token works on a loopback address as well as on any other.

## Token

To listen on an address other than loopback, set a token of at least 16
characters, without spaces. From `webui/`, after `bun run build`:

```sh
SSEBENCH_WEBUI_HOST=0.0.0.0 SSEBENCH_WEBUI_TOKEN="$(openssl rand -hex 32)" bun run start
```

The server refuses to start on such an address without a token, and refuses a
token that is too short:

```text
[Server] Refusing to listen on 0.0.0.0 without SSEBENCH_WEBUI_TOKEN. Set a token, or keep SSEBENCH_WEBUI_HOST on a loopback address (default 127.0.0.1).
```

With a token, every `/api` route and WebSocket needs it. The page itself and its
scripts are served without it, so an unauthenticated visitor sees only the token
prompt.

![The prompt for the access token](/images/webui/token.png)

The browser asks for the token once and keeps it in `sessionStorage`, which
lasts for that browser tab. A rejected token shows `The server rejected this
token.`, and a token that stops working, for example after a restart with a new
one, brings the prompt back.

Other clients send the token as a bearer token:

```sh
curl -H "Authorization: Bearer $SSEBENCH_WEBUI_TOKEN" http://127.0.0.1:3001/api/health
```

Browsers cannot set headers on a WebSocket, so the web UI offers the token as a
second subprotocol, `ssebench.token.<base64url(token)>`, next to `ssebench`. The
server selects `ssebench` and never echoes the token. A reverse proxy has to pass
the `Upgrade` and `Sec-WebSocket-Protocol` headers through.

The token travels in clear text over plain HTTP. On a network you do not trust,
put a TLS-terminating proxy in front of the server, or use an SSH tunnel.

## Origins

The API answers only its own origin. A request or WebSocket handshake with an
`Origin` header that is not the server's own host gets `403 Origin not allowed`,
so a web page in another tab cannot drive the API or open a terminal, with or
without a token.

`SSEBENCH_WEBUI_CORS_ORIGINS` lists the other origins that may call the API,
comma-separated, each as `scheme://host[:port]` without a path or wildcard:

```sh
SSEBENCH_WEBUI_CORS_ORIGINS=https://bench.example.org
```

A value that is not an origin stops the server at start. Two cases need the
setting:

- The page is served from a different origin than the API.
- A reverse proxy rewrites the `Host` header. The server compares the browser's
  `Origin` with the `Host` it receives, so it refuses the page unless the proxy
  passes the original `Host` on or the public origin is listed.

## Host names

Without a token, the server also refuses any request whose `Host` header is not a
loopback name (`localhost`, `127.0.0.0/8`, `::1`) with `403 Host not allowed`.
Without this, a page on `attacker.example` could point that name at `127.0.0.1`
and reach the API as its own origin (DNS rebinding). Reaching a token-less server
under another name, for instance through a name in `/etc/hosts`, therefore fails;
set a token to allow it.

## Terminal

The terminal WebSocket, `/api/pty/<run>`, opens a shell in the run
container with `ssebench runs exec --tty`, which the Docker backend turns into
`docker exec -it`, as the image's default user, which is `root`. A backend that
cannot run commands in a run has no terminal. A shell in the container of a run
in progress is outside the agent's restrictions: it can read the task's hidden
files under `/ssebench`. Open terminals only in runs whose agent phase is over.

`SSEBENCH_WEBUI_TERMINAL=0` makes the server refuse it with
`403 Terminal is disabled on this server` and hides the terminal tabs.
`/api/health` reports the setting as `terminal`. The switch takes `0`, `1` and
the words `true`, `false`, `yes`, `no`, `on` and `off`, and any other value stops
the server.

The switch controls only the terminal. The [assistant](#the-assistant)
below is a second way to run commands, which [hosted mode](#hosted-mode) turns off
too.

## The assistant

The **AI** tab runs OpenCode in the container, and OpenCode can run shell commands
there. The web UI passes OpenCode's permission requests on as a prompt with
**Allow**, **Deny** and **Always allow**. It sets two permission rules of its own:
OpenCode's questions, which it cannot show, are off, and the assistant reads the
project without asking.
**Always allow** covers one type of request from the agent that asked: the
conversation's own, or one of its subagents, which the prompt then says. It lasts
until you open another conversation or run, or reload the page. OpenCode decides
what it asks about, so treat the assistant as able to run commands without asking.

Anyone who can use the API can start a conversation and approve what it asks. This
does not depend on `SSEBENCH_WEBUI_TERMINAL`; only [hosted mode](#hosted-mode) turns
the assistant off.

### Apart from the agent

The agent can still be at work in the same container, so the assistant has a user
of its own there, `sse-assistant`:

- It works in its own home, not in the project. So OpenCode loads no configuration,
  plugin, skill or instructions from the project, nor from the agent's home, and it
  looks for programs only in directories on the `PATH` that nobody but root can
  change.
- Its key and its conversations are in its own home and processes, which neither
  the agent nor the task's scripts can read.
- It can read the project, but not change it.
- The web UI starts its server with a new random password each time and learns the
  port from that server's own output. It sends nothing to any other server in the
  container, whichever port that listens on.
- It stops before the run is graded, and none can start until the grade is there.
  A container kept after the run can then have one again.
- It gets the reference patch only when the run has its grade and nothing runs as
  the agent or as the user of the task's scripts any more. The agent cannot read the
  assistant's conversation, but it can see the arguments of every command the
  assistant runs. The server checks this in the container for every message that
  names the patch file or contains the whole patch, and refuses the message
  otherwise. It hands the patch over as a file that only the assistant and root can
  read.

The server ends when the web UI does.

### What to watch for

- **The assistant reads what the agent wrote**, in files and diffs. Such text can
  talk it into running commands as `sse-assistant`, which can use its key.
- **Do not have it build or test the project.** That runs the agent's code as
  `sse-assistant`, where it can read the key and the conversations. The assistant is
  told not to, but nothing stops it. The grade shows whether the build and the tests
  pass.
- **Do not paste a part of the reference patch** into a conversation before the run
  is graded. The server recognizes only the whole patch.
- **Root in the container**, such as the [terminal](#terminal), can read the key
  and the conversations, which stay there until the container is removed.

### The model and its key

The assistant uses the run's model through the
[LiteLLM proxy](/concepts/litellm-proxy), with a key that the web UI makes for it
with the proxy's master key, `LITELLM_MASTER_KEY` from `.env` or the environment.
That key is good for the run's model and the proxy's `/v1/chat/completions` only, and
for 5 dollars. What it spends is not part of the run's recorded spend.

There is no assistant without that key, in a run without a model, such as one of the
`reference` agent, and in the task container of a sidecar run. The **AI** tab then
says what is missing. The web UI takes no key of a model provider, and the page
removes one that an earlier version stored in your browser.

## Hosted mode

`SSEBENCH_WEBUI_HOSTED=1` is for a server that shows runs to people who must not
be able to change or run anything: a showcase, or a shared viewer of results. It
forces the views read-only:

| Refused with `403` | Why |
|---|---|
| Every request that is not `GET`, `HEAD` or `OPTIONS`: launch, cancel, clear, stop, remove, and starting or answering an assistant session | It would change a run or start one |
| The terminal, `/api/pty/<run>` | It runs commands in a container |
| The assistant, every `/api/containers/<run>/opencode/*` route and its event stream | It runs commands in a container, and the server would start an OpenCode server there |
| `/api/launch/doctor` | It reports on the host's Docker, `.env` and provider keys |

The server also never starts the assistant's OpenCode server in hosted mode, and
`/api/health` reports `hosted: true`, `terminal: false` and `assistant: false`,
which the UI uses to hide the launch wizard and the tabs. `SSEBENCH_WEBUI_TERMINAL=1`
does not override it, and a value of `SSEBENCH_WEBUI_HOSTED` that cannot be read
stops the server.

The runs stay readable, with their dialogs, diffs, logs, grades and reference
patches. The **reference patch** is the task's answer: a hosted server shows it
to everyone who can reach it. Combine hosted mode with a
[token](#token) when the audience is limited, and note that it does not limit the
Docker access of the server process: the process can still stop and remove
containers through the CLI, only requests are refused.

## The container image

The [container image](/webui/#in-a-container) needs the Docker socket and the
host network. Access to the socket is root access to the host. The server still
listens on `127.0.0.1`, which on the host network is the host's loopback, and the
token and origin rules apply as outside a container. Run the image only on a
machine you control.

On Kubernetes, the [Helm chart](/deployment/kubernetes#install-with-helm) runs the image
with a service account bound to the [role](/deployment/kubernetes#rbac) that the
Kubernetes backend needs, and not with the Docker socket. The server listens on all
addresses of its pod, so the chart gives it a token, and it starts in hosted mode:
read-only, with no terminal and no assistant. With `webui.hosted=false` the token holder
launches runs that spend the proxy's provider keys, and the service account can run
commands in every pod of the runs' namespace. See
[Security notes for the chart](/deployment/kubernetes#security-notes-for-the-chart).

## Exposing the web UI

If you must serve the web UI to other machines, in order of preference:

1. Keep it on loopback and use an SSH tunnel.
2. Set `SSEBENCH_WEBUI_TOKEN`, put a TLS-terminating reverse proxy in front, list
   the public origin in `SSEBENCH_WEBUI_CORS_ORIGINS` if the proxy changes `Host`,
   and firewall the server's own port.
3. Set `SSEBENCH_WEBUI_HOSTED=1` to make the server read-only. This closes the
   terminal and the assistant, and refuses launching, stopping and removing.
   `SSEBENCH_WEBUI_TERMINAL=0` alone closes the terminal only; the assistant
   remains a way to run commands, so it is no substitute for the first two.

These settings limit who can use the web UI. They do not limit what a run
container can do to the Docker host; [Integrity and egress](/deployment/integrity-and-egress)
covers that.

## Reporting a problem

To report a security problem in the web UI or anywhere else, follow
[SECURITY.md](https://github.com/42-b3yond-6ug/ssebench/blob/main/SECURITY.md).
