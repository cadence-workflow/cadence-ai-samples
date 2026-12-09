# Concept 08 prototype: Durable agent turns with Claude and Agent Substrate

Run an agent that reads a greeting, asks a human before editing it, and reads
it back. Cadence owns the conversation and the decision; Agent Substrate
owns the isolated execution environment. Neither requires CMA. Live Claude
is a hosted API, not an open-source model runtime.

## Prerequisites

- Python 3.13 and [uv](https://docs.astral.sh/uv/).
- [Local Cadence](../../README.md#start-local-cadence) on `localhost:7833`
  with its built-in `default` domain. Cadence Web is on <http://localhost:8088>.
- The default scripted demo needs no API key or Kubernetes cluster. The live
  variants below are independent: you can use real Substrate with a scripted
  model or Claude with the local synthetic fixture.

## How It Works

```mermaid
sequenceDiagram
    participant W as Cadence Workflow
    participant M as Model Activity
    participant T as Tool Activities
    participant S as Substrate actor
    participant H as Reviewer
    W->>M: Get next turn
    M-->>W: Propose edit
    W->>T: Suspend fixture
    T->>S: Save snapshot
    H->>W: Signal decision
    opt Edit approved
        W->>T: Run approved tool
        T->>S: Resume and edit
        T-->>W: Return tool result
    end
    W->>W: Continue with saved state
```

[`brain.py`](brain.py) is the Cadence Workflow. Every turn calls a model
Activity; every tool allowed to run gets a separate Activity. Before pausing for
an edit, the Workflow suspends the actor and publishes an approval ID for
that exact tool request:

```python
await call("suspend_fixture", type(None), env)
self.pending = {"approval_id": approval_id, "tool": name, "input": args}
await workflow.wait_condition(lambda: self.decision is not None)
```

Only the first decision matching that pending ID is accepted. A restarted
Worker reconstructs the pending request from history. After two complete turns,
Continue-As-New carries the transcript, actor reference, and global turn
offset into the new run. It does not reset the total turn budget.

[`hands.py`](hands.py) is the activity boundary. The Substrate variant uses a
short-lived loopback proxy which wakes the actor when the next tool connects.
The [actor](sandbox/actor.py) exposes one fixed synthetic file, not a terminal or a
general filesystem. Replacing the same value again after a lost reply is
idempotent; if the expected old value does not match, the tool reports an error.
The local synthetic fixture lives under `.tmp/scripted/` on the Worker host,
so its restart example assumes the same checkout. Model calls are not
automatically retried because a lost reply can still incur an inference charge.
The Workflow deletes its fixture on normal completion; server-side termination
or timeout can leave an actor to clean up manually.
Prompts, tool requests, and results appear in Cadence history; use synthetic data.

## Running the Sample

From `concepts/agent-isolation/08-claude-agentsubstrate/`, install the dependencies
and start the Worker. It prints `Polling default/concept-08-durable-agent`.

```bash
uv sync
uv run python main.py worker
```

In another terminal, create a workflow and copy the printed IDs:

```bash
uv run python main.py start
```

Inspect the requested edit and copy the displayed approval ID:

```bash
uv run python main.py pending <workflow-id>
```

The query shows the old and proposed values. If it returns `{}`, try again
after the first read and suspend Activities complete. To demonstrate recovery,
stop and restart the Worker before sending the decision.

Approve that exact edit and follow the workflow result across the run boundary:

```bash
uv run python main.py decide <workflow-id> <approval-id> approve
uv run python main.py result <workflow-id> --run-id <original-run-id>
```

With `approve`, expect
`Final greeting: Hello, Cadence!`; in a new run with `deny`, expect
`Final greeting: Hello, world!`. In Cadence Web, look for the signal, the separate
model and tool Activities, and the continued run under the same Workflow ID.

### Use a real Substrate sandbox

The following uses Kind with its local registry on `localhost:5001`. Install
Substrate using its [Kind quickstart](https://github.com/agent-substrate/substrate/blob/7b9999d6637b30911104b75c56160d187de96c5e/docs/get-started/quickstart.md)
at revision `7b9999d6637b30911104b75c56160d187de96c5e`. Stop after installing
`ate-system`; this sample does not need the Counter demo. Keep the quickstart's
router ingress configuration.

Set `SUBSTRATE` to the absolute path of that checkout, then build the Substrate
CLI and worker image, publish the fixture image, and register its actor template:

```bash
export ATE_CONTEXT=kind-kind
export KUBECTL_ATE="$SUBSTRATE/bin/kubectl-ate"
NODE_ARCH=$(kubectl --context "$ATE_CONTEXT" get nodes \
  -o 'jsonpath={.items[0].status.nodeInfo.architecture}')
(
  cd "$SUBSTRATE"
  go build -o bin/kubectl-ate ./cmd/kubectl-ate
  KO_DOCKER_REPO=localhost:5001 hack/run-tool.sh ko build \
    --base-import-paths --platform="linux/$NODE_ARCH" ./cmd/ateworker-gvisor
)
docker build --platform "linux/$NODE_ARCH" -t localhost:5001/cadence-agent-fixture:prototype ./sandbox
docker push localhost:5001/cadence-agent-fixture:prototype
kubectl --context "$ATE_CONTEXT" apply -f sandbox/worker-pool.yaml
"$KUBECTL_ATE" --context "$ATE_CONTEXT" create atespace cadence-agent-demo
FIXTURE_IMAGE=$(docker image inspect localhost:5001/cadence-agent-fixture:prototype \
  --format '{{index .RepoDigests 0}}')
sed "s|FIXTURE_IMAGE|$FIXTURE_IMAGE|" sandbox/actor-template.yaml |
  "$KUBECTL_ATE" --context "$ATE_CONTEXT" create actor-template -f -
```

Wait for `GOLDEN TAG` to be populated:

```bash
"$KUBECTL_ATE" --context "$ATE_CONTEXT" get actor-template greeting-fixture -a cadence-agent-demo
```

Restart the Cadence Worker with `ATE_CONTEXT` and `KUBECTL_ATE` set, then run
`uv run python main.py start --substrate` and use the same approval commands.
The actor name matches the Workflow ID. While the edit is pending, inspect it:

```bash
"$KUBECTL_ATE" --context "$ATE_CONTEXT" get actor <workflow-id> -a cadence-agent-demo
```

Expect `ACTOR_STATE_SUSPENDED` with no assigned worker. The next tool resumes
it, and Workflow completion deletes it. After a server-side timeout or
termination, remove a remaining demo actor with `"$KUBECTL_ATE" --context
"$ATE_CONTEXT" delete actor <workflow-id> -a cadence-agent-demo`.

### Use live Claude (optional)

In the Worker terminal, install the Claude SDK and opt in to live model calls
with `ANTHROPIC_API_KEY` supplied in the environment:

```bash
uv sync --extra claude
CADENCE_DEMO_ENABLE_CLAUDE=1 uv run --extra claude python main.py worker
```

Start with `uv run python main.py start --model <claude-model-id>`. Add
`--substrate` to use the real sandbox. The same approval applies; the exact
model wording and number of turns can vary. This path can incur API charges.

### Tests

Run the unit tests first, then include local Cadence and Substrate as available:

```bash
uv run --with 'pytest==8.3.5' pytest -q
TEST_CADENCE=1 uv run --with 'pytest==8.3.5' pytest -q
TEST_CADENCE=1 TEST_SUBSTRATE=1 uv run --extra claude --with 'pytest==8.3.5' pytest -q
```

The final command assumes the Substrate setup and exported variables above.
Expect 11 passing tests with all options enabled. Integration tests use the
scripted model; the Claude adapter test uses a mock HTTP response and requires
no API key.

## References

- [`brain.py`](brain.py), [`hands.py`](hands.py), [`sandbox/actor.py`](sandbox/actor.py)
- [Cadence Python SDK](https://github.com/cadence-workflow/cadence-python-client)
- [Substrate CLI](https://github.com/agent-substrate/substrate/blob/7b9999d6637b30911104b75c56160d187de96c5e/docs/reference/kubectl-ate.md)
- [Claude Messages API](https://platform.claude.com/docs/en/api/messages)
