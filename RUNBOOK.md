# Fresh-machine execution guide

This guide prepares a Debian or Ubuntu host for vLLM and runs benchmark
investigations inside a Kali Linux container.

```mermaid
flowchart LR
    subgraph host["Host — steps 1–7"]
        check["Check disk and GPU"] --> install["Install Docker and vLLM"]
        install --> configure["Configure one model and SSH"]
        configure --> container["Build and start Kali"]
    end

    subgraph kali["Kali container — steps 8–12"]
        verify["Verify tools and host access"] --> pcaps["Download and verify PCAPs"]
        pcaps --> validate["Validate local models"]
        validate --> run["Run benchmark"]
        run --> dashboard["Build dashboard"]
    end

    container --> verify
```

The container uses the host network to reach vLLM and SSH; no tunnel or port
forwarding is required.

Run host-side commands from a root shell. If necessary, enter one with
`sudo -i`.

## Before you start

| File | Purpose | Action |
|---|---|---|
| `config/benchmark_orchestrator.json` | Records the study environment | Leave unchanged |
| `config/benchmark_orchestrator.local.json` | Defines the current machine | Adapt before execution |

Selected model commands cannot contain `REPLACE_*` markers. GPU indexes,
tensor parallelism, context length, batching, and memory use must match the
selected model, hardware, driver, and vLLM release.

> [!WARNING]
> The agent runs shell commands without confirmation. Use a disposable machine
> without personal data or unrelated credentials.

The PCAPs occupy 73.33 GiB. Allow additional disk space for model weights,
sessions, and Docker.

## 1. Check the host

```bash
df -h /
nvidia-smi
```

Do not continue until the accelerator driver works. The supplied commands use
CUDA but do not assume a particular NVIDIA card. Other vLLM backends require
their own installation and command settings.

## 2. Install host prerequisites

```bash
apt-get update
apt-get install -y \
  ca-certificates \
  curl \
  git \
  iproute2 \
  openssh-server \
  python3

systemctl enable --now ssh
```

### Docker

Skip this subsection if `docker version` already works.

```bash
. /etc/os-release

install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$ID/gpg" \
  -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/$ID
Suites: $VERSION_CODENAME
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

apt-get update
apt-get install -y \
  docker-ce \
  docker-ce-cli \
  containerd.io \
  docker-buildx-plugin

systemctl enable --now docker
docker version
```

## 3. Clone the repository

```bash
git clone https://github.com/maureille/agentic-pcap.git "$HOME/agentic-pcap"
cd "$HOME/agentic-pcap"
export REPO_DIR="$(pwd -P)"
```

The remaining host commands assume the same shell and repository path.

## 4. Install vLLM on the host

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"

cd "$REPO_DIR"
uv venv --python 3.12 --seed .venv-vllm
source .venv-vllm/bin/activate
uv pip install vllm --torch-backend=auto
vllm --version
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
deactivate
```

For gated models, accept their terms on Hugging Face and authenticate:

```bash
uvx hf auth login
```

To download one model before starting the benchmark:

```bash
uvx hf download "<MODEL_REPOSITORY_ID>"
```

This is optional but avoids including a large first download in the vLLM
startup timeout.

## 5. Adapt the local vLLM configuration

```bash
cd "$REPO_DIR"
pwd -P
grep -n "REPLACE_" config/benchmark_orchestrator.local.json
nano config/benchmark_orchestrator.local.json
```

Set `remoteWorkingDirectory` to the exact output of `pwd -P`; `$HOME` and `~`
are not expanded in this field.

For each model you plan to use, replace:

| Marker | Value |
|---|---|
| `REPLACE_GPU_IDS` | Visible GPU indexes, for example `0` or `0,1` |
| `REPLACE_GPU_COUNT` | Tensor-parallel size |
| `REPLACE_GPU_MEMORY_FRACTION` | vLLM GPU-memory utilization |
| `REPLACE_CONTEXT_LENGTH` | Context length supported by the available memory |
| `REPLACE_BATCHED_TOKENS` | Maximum batched tokens |
| `REPLACE_CONCURRENT_SEQUENCES` | Maximum simultaneous vLLM sequences |

Review the selected model ID, data type or quantization, parsers, chat template,
and flags against the installed vLLM release. Start with one benchmark worker
and one active batch. Unused model commands may retain their markers, but do
not select those models.

Check the JSON after editing:

```bash
python3 -m json.tool config/benchmark_orchestrator.local.json >/dev/null
```

Keep `config/benchmark_orchestrator.json` unchanged as the study record. Step
10 performs a one-capture validation.

## 6. Configure container-to-host SSH

Use a dedicated key for the disposable benchmark machine:

```bash
export BENCHMARK_VLLM_SSH_HOST=127.0.0.1
export BENCHMARK_VLLM_SSH_USER="$(id -un)"
export BENCHMARK_VLLM_SSH_PORT=22
export BENCH_SSH_DIR="$HOME/.agentic-pcap-ssh"

mkdir -p "$BENCH_SSH_DIR" "$HOME/.ssh"
chmod 700 "$BENCH_SSH_DIR" "$HOME/.ssh"

ssh-keygen -t ed25519 \
  -C "agentic-pcap-benchmark" \
  -N "" \
  -f "$BENCH_SSH_DIR/id_ed25519"

cat "$BENCH_SSH_DIR/id_ed25519.pub" >>"$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys" "$BENCH_SSH_DIR/id_ed25519"

ssh-keyscan -H 127.0.0.1 >"$BENCH_SSH_DIR/known_hosts"

ssh \
  -i "$BENCH_SSH_DIR/id_ed25519" \
  -o UserKnownHostsFile="$BENCH_SSH_DIR/known_hosts" \
  -p "$BENCHMARK_VLLM_SSH_PORT" \
  "$BENCHMARK_VLLM_SSH_USER@$BENCHMARK_VLLM_SSH_HOST" \
  'hostname && nvidia-smi'
```

Do not reuse a personal SSH key. The benchmark container can use this key to
run commands on the host.

## 7. Build and start Kali

```bash
cd "$REPO_DIR"
docker build --pull \
  -t agentic-pcap-kali \
  -f docker/Dockerfile \
  docker
```

Persist OpenCode state so interrupted sessions can be resumed:

```bash
mkdir -p "$HOME/.local/share/agentic-pcap/opencode"

docker run -d \
  --init \
  --name agentic-pcap-bench \
  --network host \
  --env BENCHMARK_VLLM_SSH_HOST="$BENCHMARK_VLLM_SSH_HOST" \
  --env BENCHMARK_VLLM_SSH_USER="$BENCHMARK_VLLM_SSH_USER" \
  --env BENCHMARK_VLLM_SSH_PORT="$BENCHMARK_VLLM_SSH_PORT" \
  --mount "type=bind,src=$REPO_DIR,dst=/workspace" \
  --mount "type=bind,src=$BENCH_SSH_DIR,dst=/root/.ssh,readonly" \
  --mount "type=bind,src=$HOME/.local/share/agentic-pcap/opencode,dst=/root/.local/share/opencode" \
  agentic-pcap-kali \
  sleep infinity

docker exec -it agentic-pcap-bench bash
```

The following sections run inside Kali, where the repository is mounted at
`/workspace`. The `docker run` command passes the three
`BENCHMARK_VLLM_SSH_*` connection variables into the container.

## 8. Check the container

```bash
cd /workspace

opencode --version
hf version
tshark --version
capinfos --version
editcap --version
tcpdump --version

python3 prompts/prompt_variants.py --check

ssh -p "$BENCHMARK_VLLM_SSH_PORT" \
  "$BENCHMARK_VLLM_SSH_USER@$BENCHMARK_VLLM_SSH_HOST" \
  'hostname && nvidia-smi'
```

The repository's `opencode.json` already contains the six local vLLM model
IDs.

For hosted providers, authenticate only with those you intend to use:

```bash
opencode auth login
opencode auth list
```

Hosted calls may incur charges.

## 9. Download the PCAPs

```bash
cd /workspace

hf download maureille/agentic-pcap SHA256SUMS \
  --repo-type dataset \
  --local-dir dataset

hf download maureille/agentic-pcap \
  --repo-type dataset \
  --include 'data/pcaps/**' \
  --local-dir dataset

cd dataset
sha256sum --check SHA256SUMS
cd /workspace
```

The runner uses one linked workspace per capture:

```mermaid
flowchart LR
    release["Hugging Face dataset"] -->|"download and checksum"| files["dataset/data/pcaps/run*.pcap"]
    files -->|"relative links"| workspaces["pcap-env/pcap-env-{id}/run{id}.pcap"]
    workspaces --> runner["Benchmark runner"]
```

```bash
mkdir -p pcap-env
find dataset/data/pcaps -type f -name 'run*.pcap' -print0 |
while IFS= read -r -d '' file; do
  run="$(basename "$file" .pcap)"
  directory="pcap-env/pcap-env-${run#run}"
  mkdir -p "$directory"
  target="$(realpath --relative-to="$directory" "$file")"
  ln -sfn "$target" "$directory/$(basename "$file")"
done
```

The first command below must print `44`; the second must print nothing:

```bash
find pcap-env -type l -name '*.pcap' | wc -l
find pcap-env -xtype l -print
```

## 10. Validate one local model

```mermaid
flowchart LR
    port["Confirm port 8016 is free"] --> screen["Open a persistent screen session"]
    screen --> capture["Start one capture with one model"]
    capture --> endpoint["Check /v1/models while vLLM is running"]
    endpoint --> outcome{"Run succeeds?"}
    outcome -- "No" --> adjust["Adjust local model settings"]
    adjust --> port
    outcome -- "Yes" --> another{"Another local model?"}
    another -- "Yes" --> capture
    another -- "No" --> full["Run the full queue in step 11"]
```

Port 8016 must be free before the orchestrator starts vLLM. This command should
print nothing:

```bash
ssh -p "$BENCHMARK_VLLM_SSH_PORT" \
  "$BENCHMARK_VLLM_SSH_USER@$BENCHMARK_VLLM_SSH_HOST" \
  "ss -ltn | grep ':8016 ' || true"
```

Open a persistent shell:

```bash
screen -S benchmark
```

Inside `screen`, run one capture with one model and one prompt variant:

```bash
cd /workspace
python3 scripts/orchestrate_benchmarks.py \
  --config config/benchmark_orchestrator.local.json \
  --runs 1234
```

Build a one-model queue in the interactive menu. The orchestrator starts vLLM
on the host, runs the investigation, and stops the server afterward.

While vLLM is running, its endpoint should answer from another Kali shell:

```bash
curl -fsS http://127.0.0.1:8016/v1/models | jq
```

Detach from `screen` with `Ctrl-a d`. To reconnect from the host:

```bash
docker exec -it agentic-pcap-bench bash
screen -r benchmark
```

Validate each local model separately before creating a larger queue.

## 11. Run the benchmark

From the same `screen` session, run:

```bash
cd /workspace
python3 scripts/orchestrate_benchmarks.py \
  --config config/benchmark_orchestrator.local.json
```

The orchestrator builds the queue interactively. One complete model batch
contains 44 captures and six prompt variants.

If a run is interrupted, start the same command again. The orchestrator will
offer to resume the state saved under `runs/_orchestrator/`.

## 12. Results

```mermaid
flowchart TD
    runs["runs/"] --> investigations["{provider}--{model}/{timestamp}/{prompt}/{reasoning}/run{id}/<br/>Individual investigations"]
    runs --> orchestration["_orchestrator/<br/>State and logs"]
    runs --> summaries["_summaries/<br/>Aggregate CSV files and dashboard"]
```

Rebuild the dashboard inside Kali:

```bash
cd /workspace
python3 scripts/render_general_dashboard.py \
  runs \
  --output-dir runs/_summaries \
  --clean
```

All results persist on the host through the `/workspace` bind mount.

## Reproduction note

This guide installs current Kali, OpenCode, and vLLM releases. The exact
versions used for the published sessions are recorded under
`reproducibility/`. The pinned Gemma templates and their Apache-2.0 provenance
are documented in `vllm_parsers/README.md`.

## References

- [Docker Engine on Debian](https://docs.docker.com/engine/install/debian/)
- [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker host networking](https://docs.docker.com/engine/network/drivers/host/)
- [Official Kali Linux container image](https://www.kali.org/docs/containers/official-kalilinux-docker-images/)
- [vLLM installation](https://docs.vllm.ai/en/latest/getting_started/installation/)
- [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/guides/cli)
- [OpenCode providers](https://opencode.ai/docs/providers/)
