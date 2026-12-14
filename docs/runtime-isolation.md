# Experimental Runtime Isolation profiles

**Status: experimental, scoped profiles only.** The macOS 14.6 arm64 backend uses Apple's
deprecated `/usr/bin/sandbox-exec`. A Linux Bubblewrap reference backend has passed a bounded
qualification in Debian 13.8 ARM64 under a disposable Lima VZ VM. The earlier Ubuntu 24.04
evaluation remains blocked because its non-root user namespace preflight failed; it was not
weakened to force the feature. Neither profile is a general-purpose or production-qualified Agent
sandbox.

The macOS feature generates a per-run Seatbelt profile in a private temporary directory and removes
the directory when the foreground command exits or receives an interrupt/termination signal.

This profile tests a narrow disposable process boundary. With `--agent-token-file`, it can also
provide a Grant-bound MCP channel through a host-side relay into the existing Broker. It is not a
general Agent runtime, a VM, a production guarantee, or a substitute for GrantFence’s Broker. Do
not use it with production data.

The Linux backend is separate. `grantfence runtime backend` reports its non-root Bubblewrap
preflight. The currently qualified guest is Debian 13.8 ARM64 with Bubblewrap 0.12.0. It requires
unprivileged user namespaces, denies TCP egress, and can expose one private Unix-domain MCP relay
socket. CPU, memory, and process ceilings are **not enforced** because the guest has no cgroup v2
delegation. Other distributions and kernels are not implied by this one guest result.

## Check backend availability

```bash
uv run grantfence runtime backend
```

The command selects the platform backend and performs a small `sandbox-exec` or Bubblewrap
preflight. Availability does not mean the full filesystem/network policy is supported; the
platform tests in `tests/test_runtime_isolation.py` and `tests/test_runtime_linux.py` exercise
specific restrictions.

## Run a synthetic process

Prepare a harmless file outside the runtime workspace, and use an Agent principal and active Grant
already present in the selected local Broker:

```bash
mkdir -p /private/tmp/gf-demo-protected
printf 'synthetic-only\n' > /private/tmp/gf-demo-protected/fixture.txt
chmod 600 /private/tmp/gf-demo-protected/fixture.txt

uv run grantfence runtime run \
  --state-dir .grantfence \
  --endpoint http://127.0.0.1:8765 \
  --agent-id '<agent-principal-id>' \
  --grant-id '<active-grant-id>' \
  --protect /private/tmp/gf-demo-protected \
  -- /bin/sh -c 'printf "workspace-ok\\n" > allowed.txt; cat /private/tmp/gf-demo-protected/fixture.txt'
```

The protected `cat` should fail with `Operation not permitted`; the process can still write
`allowed.txt` in its disposable workspace. The command prints a host-side JSON summary and deletes
the workspace. The `--protect` path must exist and resolve outside the temporary runtime tree.
GrantFence also protects the state directory containing SQLite and the operator token. The child
receives a minimized environment and no Agent token, Operator token, sink key, or Grant ID.

To inspect the expected denial as an exit status instead of printing an error, change the final
command to:

```bash
-- /bin/sh -c 'printf ok > allowed.txt; cat /private/tmp/gf-demo-protected/fixture.txt >/dev/null 2>&1; test $? -ne 0'
```

Revoke the selected Grant from another terminal with the existing operator command:

```bash
uv run grantfence revoke --state-dir .grantfence --endpoint http://127.0.0.1:8765 \
  --grant '<active-grant-id>'
```

Revocation does not terminate the runtime. The command above is shell-only and does not provide
protected Tool mediation. To enable the experimental runtime-bound MCP relay, give the launcher a
separate Agent token file with owner-only permissions (the Agent token remains host-side; the
child receives only a random capability scoped to that relay):

```bash
chmod 600 /path/to/agent.token
uv run grantfence runtime run \
  --state-dir .grantfence --endpoint http://127.0.0.1:8765 \
  --agent-id '<agent-principal-id>' --grant-id '<active-grant-id>' \
  --agent-token-file /path/to/agent.token \
  --protect /private/tmp/gf-demo-protected \
  -- "$(uv run python -c 'import sys; print(sys.executable)')" -c '
import asyncio, json, os
from mcp import Client
from mcp.client.streamable_http import httpx2, streamable_http_client

async def main():
    headers = {"Authorization": "Bearer " + os.environ["GRANTFENCE_MCP_CAPABILITY"]}
    async with httpx2.AsyncClient(headers=headers, timeout=5, trust_env=False) as http:
        async with Client(streamable_http_client(os.environ["GRANTFENCE_MCP_URL"],
                http_client=http), read_timeout_seconds=10) as client:
            tools = await client.list_tools()
            print(json.dumps({"tools": [tool.name for tool in tools]}))
            result = await client.call_tool("<registered-tool-name>", {"<arg>": "<value>"},
                meta={"grantfenceOperationId": "demo-op-001"})
            print(result.content[0].text)

asyncio.run(main())'
```

Replace the tool and argument placeholders with a registered cooperative MCP route. The channel
exposes only those registered routes. Tool listing queries the Broker; every tool call is submitted
through the existing Broker queue, reservation, dispatch and cooperative-commit APIs, so authority
is revalidated on the Broker path. The Agent can read the relay capability from its own environment;
that capability is intentionally available to untrusted code but does not reveal the Broker Agent
token, operator token, sink key, database, or another Grant. Do not give a Grant ID as a tool
argument. Restarting the relay checks the Agent token and active Grant again.

For a real revocation exercise, pause the child after its first committed call, run the operator
`grantfence revoke` command above, then ask it to make a new call. The existing Broker must reject
the reservation with `AUTHORITY_REVOKED`; this does not terminate harmless local runtime work.
Only the independently verified cooperative sink may support a scoped `CLOSED` receipt. Other
external effects remain `UNKNOWN` until their own terminal evidence/fencing contract is verified.

## Current policy and evidence

- Child writes are allowed only under a new mode-0700 workspace in `/private/tmp`.
- Child reads are allowed for that workspace and a small tested macOS executable/library baseline.
- Other host paths are denied by default. The explicit system read allowlist is not suitable for
  synthetic protected resources; the CLI rejects `--protect` paths overlapping that allowlist.
- Network egress is denied by default. In relay mode, one TCP port on loopback is allowed so the
  child can reach only its runtime-bound relay. In shell-only mode, the configured Broker port is
  reachable without a credential. This port rule conveys no credentials.
- The host-side CLI checks that the Broker matches the selected state directory and that the Agent
  owns the active Grant at launch. Agent/Grant identifiers remain host-side metadata.
- The environment is reconstructed with a workspace `HOME`, `TMPDIR`, `XDG_CACHE_HOME`, and a
  minimal system `PATH`; host proxy variables and credentials are not inherited.
- Tests cover workspace read/write, configured protected-file read/write, symlink and hard-link
  attempts, repository and cross-runtime workspace access, environment scrubbing, loopback port
  allow/deny behavior, external egress denial, unauthenticated Broker routes, hidden operator token,
  Grant-to-Agent binding, revocation during a running workspace process, and independent runtime
  survival.

## Ubuntu Linux reference evaluation (2026-12-13)

The reproducible guest definition and raw inspection results remain in local ignored release
evidence and are not included in the public source tree. The VM was created
with Lima 2.3.1 VZ on Apple Silicon, Ubuntu 24.04.5 ARM64, 2 vCPU, 2 GiB RAM, 12 GiB disk, plain
mode, no host mounts, no configured port forwards, proxy environment propagation disabled, and
`networkOpts.hostLoopback: false`. Bubblewrap 0.9.0-1ubuntu0.3 was installed from Ubuntu. Its
binary is regular mode 0755 (not setuid). Python is 3.12.3.

Observed guest preflight:

- `unshare -Ur true` as `gfdev` fails writing `/proc/self/uid_map` with `Operation not permitted`.
- Bubblewrap as `gfdev` fails creating the network namespace (`RTM_NEWADDR: Operation not
  permitted`). The exact required namespace set therefore does not pass.
- Bubblewrap succeeds when invoked as root. This was a diagnostic observation only; no runtime
  workload was executed as root or represented as evidence for the intended unprivileged profile.
- cgroup v2 controllers are present, but the guest user cannot write the cgroup root or its
  `user.slice`; no delegated runtime scope is available.
- The guest has an outbound default route for provisioning. Lima plain mode is not an egress
  firewall; this is not proof of network isolation. No external model/API request was made.

The Linux backend gate is **BLOCKED** in this VM. No Linux sandbox backend, protected-resource
denial, mediated operation, revocation, process lifecycle, or Linux installed-Wheel scenario is
claimed. Do not run `grantfence runtime` as root to work around this result. Enabling namespaces,
changing guest kernel policy, setting a setuid Bubblewrap binary, or using a privileged launcher
requires a separate security decision and has not been done. The test `test_runtime_relay_supports_scoped_unix_socket`
does pass on macOS: it confirms the existing relay can use a private UDS with the official MCP
client and still route a protected effect through the Broker. It does not prove Linux mediation.

## Debian 13 Linux runtime qualification (2026-12-13)

The Ubuntu BLOCKED result above is preserved as a separate platform result. A fresh Debian 13.8
ARM64 VZ guest was qualified with 2 vCPU, 2 GiB RAM, 12 GiB disk, Lima plain mode, no host mounts,
no forwarded ports, proxy propagation disabled, and host-loopback access disabled. It used Python
3.13, Bubblewrap 0.12.0 (`/usr/bin/bwrap`, mode 0755, not setuid), and the installed GrantFence
wheel. Raw setup, guest preflight, smoke result, and test output remain in local ignored release
evidence and are not included in the public source tree.

The actual non-root preflight passed. It created distinct user, mount, PID, network, IPC, and UTS
namespaces; the workload ran as UID 1000/PID 2 with zero effective capabilities, an empty route
table, a private 64 MiB `/tmp`, and a writable private `/workspace`. The host's `/etc/passwd`,
operator `.ssh` directory, and test checkout were not visible in the runtime. Five dedicated Linux
boundary/lifecycle tests and two installed-wheel MCP runtime tests passed. The end-to-end scenario
used an official MCP 2.2.0 client, UDS relay, actual Broker, and independent SQLite Effect Sink. It
observed a committed effect before revocation, denied a new reservation after revocation, and a
continued effect for an independent Grant.

This qualifies only the named disposable Debian guest and exact tested profile. It does not prove
resistance to kernel or Bubblewrap vulnerabilities, VM escape, arbitrary upstream MCP fencing, or
operation on other distributions. No cgroup resource ceiling, actual Agent framework, or Codex
process was exercised. Lima plain mode does not make guest provisioning egress-free. Cancellation,
timeout, process death, and absence of a finite-time observed effect do not establish remote
closure. Only the fixture sink's explicit terminal evidence supports its scoped CLOSED receipt;
other operations remain UNKNOWN.

## Limits

- The Seatbelt profile was tested on this MacBook Air M3 (arm64), macOS 14.6 (23G80). The Linux
  Bubblewrap profile was tested only in the named Debian 13.8 ARM64 Lima guest; Ubuntu 24.04 on a
  separate guest remains BLOCKED.
- macOS labels `sandbox-exec` deprecated. This prototype is not qualified for production security.
- No Agent framework or actual Codex process has been launched under this policy. The tested shell
  profile cannot run the project’s Python environment because the host interpreter lives outside
  the minimal system allowlist and command-line developer tools are unavailable in the child.
- The tested relay uses MCP Streamable HTTP, not stdio. It is a fixture reference integration; no
  framework Agent or real Codex process was launched. Runtime Control Center state is not
  implemented.
- The Broker port may be reachable at local addresses on the host. Broker APIs still require their
  existing credentials. The runtime does not receive one.
- Linux PID namespace teardown was tested when its leader exits. CPU/memory/PID resource ceilings
  are not enforced; SIGKILL/host-crash or hostile kernel-escape resistance is not claimed.
- Keychain/TCC access, Seatbelt escape resistance, simultaneous privileged host action, and other
  macOS releases were not tested. External effects remain subject to the existing UNKNOWN/closure
  evidence rules.

The integrated scenario ran two isolated MCP SDK fixture clients through separate relays, one Broker,
and an independent cooperative sink. It checks direct file denial, relay/admin separation, wrong
Grant argument rejection, replay/idempotency, payload conflict, A revocation while both processes
remain alive, no new A queue reservation, continued B effects, and sink fence evidence. Raw output
is preserved in local ignored runtime-mediation evidence. The macOS case remains an experimental
Seatbelt scope. Linux qualification is limited to the named Debian guest and the exact 0.0.1a2
candidate remains `NOT_RUN` on Debian.
See the [threat model](threat-model.md) and
[compatibility matrix](compatibility.md) for the exact limits.

The separate [model connectivity design](design/runtime-model-connectivity.md) describes the
optional Model Gateway path. The local reference demo does not call a provider, and actual isolated
LLM execution remains `BLOCKED`.
