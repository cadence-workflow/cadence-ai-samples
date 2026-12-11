# Concept 01-c: Run an Agent in Agent Substrate

Ask an OpenAI Agents SDK agent to write a greeting, just like in Concept 01-b.
Here, the agent runs in a gVisor sandbox managed by
[Agent Substrate](https://github.com/agent-substrate/substrate). Cadence and
Ollama run on your computer. No OpenAI account or paid inference is needed.

## Prerequisites

- Python 3.13 and [uv](https://docs.astral.sh/uv/).
- Docker Desktop, Go, and `kubectl` for the local Substrate cluster.
- [Local Cadence](../../README.md#start-local-cadence) with the `default` domain.
- [Ollama](https://ollama.com/) running on the host. Download the same model
  used by the other greeting variants:

  ```bash
  ollama pull qwen2.5:0.5b
  ```

## How It Works

```mermaid
flowchart LR
  W["Cadence Workflow"] --> A["Activity"]
  subgraph S["Substrate sandbox"]
    G["Greeting agent"]
  end
  A <-->|"Actor proxy"| G
  G -->|"Egress policy"| P["Ollama proxy"]
  P -->|"Chat request"| O["Host Ollama"]
```

One [Activity](activity.py) creates an actor from the greeting image, installs
the actor's egress policy, sends the prompt, and attempts to delete the actor:

```python
try:
    await _run_ate("create", "actor", actor, "--template", TEMPLATE)
    await _run_ate("create", "egress-policy", actor, "-f", str(EGRESS_POLICY))
    return await _call_actor(actor, prompt)
finally:
    # Cleanup failures are logged in the full implementation.
    await _run_ate("delete", "actor", actor, ignore_not_found=True)
```

The CLI proxy binds to a temporary loopback port and wakes the actor when the
Activity connects. The [actor](sandbox/actor.py) runs the agent and returns the
greeting over HTTP. The Worker uses Python's standard HTTP client against
that loopback port. It does not follow redirects and only accepts a small,
uncompressed JSON response. Cadence records the prompt and result as one Activity.

The [Substrate policy](sandbox/egress-policy.yaml) allows outbound HTTP to the
Ollama proxy service on port `8080`. The [proxy](sandbox/ollama-egress-proxy.yaml)
accepts only `POST /v1/chat/completions` and forwards it to host Ollama. The
actor has no provider credentials and the Agents SDK's tracing is disabled.

## Running the Sample

### Prepare Substrate

Follow steps 1–3 of the [Substrate Kind quickstart](https://github.com/agent-substrate/substrate/blob/7b9999d6637b30911104b75c56160d187de96c5e/docs/get-started/quickstart.md),
checking out `7b9999d6637b30911104b75c56160d187de96c5e` before creating the cluster.
Keep the quickstart's router ingress configuration. Skip the Counter demo.
The commands below assume the default `kind-kind` context and local registry
at `localhost:5001`.

From the repository root, enter the sample directory:

```bash
cd concepts/agent-isolation/01-c-agentsubstrate-agent-call
```

Set `SUBSTRATE` to the absolute path of your Substrate checkout. Build the CLI
and publish the gVisor worker image for the Kind node's architecture:

```bash
export ATE_CONTEXT=kind-kind
export KUBECTL_ATE="$SUBSTRATE/bin/kubectl-ate"
NODE_ARCH=$(kubectl --context "$ATE_CONTEXT" get nodes \
  -o 'jsonpath={.items[0].status.nodeInfo.architecture}')
(
  cd "$SUBSTRATE" &&
    go build -o bin/kubectl-ate ./cmd/kubectl-ate &&
    KO_DOCKER_REPO=localhost:5001 hack/run-tool.sh ko build \
      --base-import-paths --platform="linux/$NODE_ARCH" ./cmd/ateworker-gvisor
)
```

Check that Docker can reach host Ollama. The command should print `Ollama reachable`.

```bash
docker run --rm curlimages/curl:8.11.1 \
  -sf http://host.docker.internal:11434/api/tags >/dev/null && echo "Ollama reachable"
```

Publish the actor image to the same local registry:

```bash
docker build --platform "linux/$NODE_ARCH" \
  -t localhost:5001/cadence-concept-01-c-agent:local ./sandbox
docker push localhost:5001/cadence-concept-01-c-agent:local
```

<details>
<summary>TLS certificate errors while building or pulling images</summary>

If `pip install` fails during the build, pass your trusted CA bundle as a
BuildKit secret and then push the image as above. The bundle stays out of
the finished image.

```bash
docker build --platform "linux/$NODE_ARCH" \
  --secret id=pip_cert,src=/path/to/trusted-ca.pem \
  -t localhost:5001/cadence-concept-01-c-agent:local ./sandbox
```

If Kind cannot pull the nginx image but host Docker can, import the image into
Kind's container runtime before checking the proxy rollout.

```bash
sample_platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
docker pull --platform "$sample_platform" nginx:1.27.5-alpine
docker save --platform "$sample_platform" nginx:1.27.5-alpine |
  docker exec -i kind-control-plane ctr --namespace=k8s.io images import --digests -
```

</details>

Install the sample's gVisor WorkerPool and Ollama proxy, then create the
Substrate atespace (the namespace for its actor resources):

```bash
kubectl --context "$ATE_CONTEXT" apply -f sandbox/worker-pool.yaml
kubectl --context "$ATE_CONTEXT" apply -f sandbox/ollama-egress-proxy.yaml
"$KUBECTL_ATE" --context "$ATE_CONTEXT" create atespace cadence-concept-01-c
```

Register the actor template using the published image digest:

```bash
AGENT_IMAGE=$(docker image inspect localhost:5001/cadence-concept-01-c-agent:local \
  --format '{{index .RepoDigests 0}}')
sed "s|AGENT_IMAGE|$AGENT_IMAGE|" sandbox/actor-template.yaml |
  "$KUBECTL_ATE" --context "$ATE_CONTEXT" create actor-template -f -
```

Check that the Ollama proxy rolls out successfully and that the template's
`GOLDEN TAG` column is populated. Recheck the template if the column is still
empty; Substrate prepares its starting snapshot asynchronously.

```bash
kubectl --context "$ATE_CONTEXT" -n cadence-concept-01-c \
  rollout status deployment/ollama-egress-proxy --timeout=120s
"$KUBECTL_ATE" --context "$ATE_CONTEXT" \
  get actor-template greeting-agent -a cadence-concept-01-c
```

### Run the Workflow

Install the host dependencies and start the Worker from the sample directory.
Use the terminal where you exported `KUBECTL_ATE` and `ATE_CONTEXT` in
**Prepare Substrate**. In a fresh terminal, set `SUBSTRATE` to the checkout
path and repeat those two exports before starting the Worker.
Expect `Worker polling domain=default task_list=concept-01-c-agentsubstrate`.

```bash
uv sync --locked
uv run python worker.py
```

In another terminal in the same directory, submit the greeting prompt.
The starter prints a `workflow_id` and `run_id` and exits.

```bash
uv run python start.py
```

In [Cadence Web](http://localhost:8088), find that Workflow in the `default`
domain. Expect `Completed`, a short greeting as the result, and one
`concept.run_substrate_agent` Activity in History. To try another prompt,
edit `PROMPT` in [`start.py`](start.py) and submit a new Workflow.

From a terminal with `KUBECTL_ATE` and `ATE_CONTEXT` exported, check that the
Activity removed its temporary actor. Expect no actors in the sample's
atespace after the Workflow completes:

```bash
"$KUBECTL_ATE" --context "$ATE_CONTEXT" get actors -a cadence-concept-01-c
```

If the Worker was killed before cleanup, use its logged actor name to remove
that actor:

```bash
"$KUBECTL_ATE" --context "$ATE_CONTEXT" delete actor <actor-name> -a cadence-concept-01-c
```

### Finish

Once the Workflow has completed, press **Ctrl+C** in the Worker terminal.
Keep the setup if you plan to run the sample again. To remove only this
sample's resources and leave the Kind cluster running, confirm no actors
remain, then delete the actor template, atespace, and Kubernetes namespace
in that order:

```bash
"$KUBECTL_ATE" --context "$ATE_CONTEXT" delete actor-template greeting-agent -a cadence-concept-01-c &&
  "$KUBECTL_ATE" --context "$ATE_CONTEXT" delete atespace cadence-concept-01-c &&
  kubectl --context "$ATE_CONTEXT" delete namespace cadence-concept-01-c
```

### Run the offline tests

Run the tests without Cadence, Substrate, or Ollama. Expect eight passing tests
covering actor lifecycle, proxy startup diagnostics, and greeting response checks.

```bash
uv run python -m unittest -v
```

## References

- [01-a Docker Sandboxes](../01-a-docker-sandboxes-agent-call/README.md): the
  same greeting in a Docker Sandbox microVM.
- [01-b Kubernetes Agent Sandbox](../01-b-agent-sandbox-agent-call/README.md):
  the same greeting in an Agent Sandbox Pod.
- [`workflow.py`](workflow.py), [`activity.py`](activity.py), and
  [`sandbox/actor.py`](sandbox/actor.py).
- [Substrate CLI](https://github.com/agent-substrate/substrate/blob/7b9999d6637b30911104b75c56160d187de96c5e/docs/reference/kubectl-ate.md)
  and [actor egress](https://github.com/agent-substrate/substrate/blob/7b9999d6637b30911104b75c56160d187de96c5e/docs/guides/egress-traffic.md).
- [Cadence Python SDK](https://github.com/cadence-workflow/cadence-python-client)
  and [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/).
