# Script architecture

The `scripts/` tree provides three command-line workflows: orchestration,
benchmark execution, and report generation.

```mermaid
flowchart LR
    orchestration["orchestrate_benchmarks.py<br/>queue and provider lifecycle"]
    benchmark["run_benchmark.py<br/>schedule and execute investigations"]
    session["OpenCode session<br/>managed PCAP workspace"]
    artifacts[("Retained run artifacts")]
    reporting["render_general_dashboard.py<br/>score and aggregate results"]
    outputs[("CSV metrics<br/>HTML dashboards")]
    state[("Queue and resume state")]

    orchestration -->|"starts benchmark batches"| benchmark
    orchestration --> state
    benchmark --> session
    session --> artifacts
    artifacts --> reporting
    reporting --> outputs
```

## Feature ownership

| Area | Responsibility | Start here |
|---|---|---|
| `agentic_pcap/orchestration/` | Queue construction, configuration, persisted state, benchmark subprocesses, and local or remote provider lifecycle | `cli.py`, then `engine.py` |
| `agentic_pcap/benchmark/` | Investigation execution, process control, PCAP-aware scheduling, workspace leases, and repair continuation | `cli.py`, then `execution.py` or `scheduling.py` |
| `agentic_pcap/reporting/` | Artifact discovery, scoring, token and cost normalization, aggregation, CSV output, and HTML rendering | `cli.py`, then `pipeline.py` |
| Shared package modules | Repository paths, run mappings, managed workspaces, OpenCode integration, session rendering, and result handling | `paths.py`, `runs.py`, `workspace.py`, `opencode.py`, `session_render.py`, and `results.py` |

## Package boundaries

The files directly under `scripts/` are stable command-line entry points.
Configuration, documentation, and subprocess calls may refer to these paths
directly.

Package-root interfaces provide stable imports for command-line entry points
and external callers. Feature behavior remains inside the three feature
packages, which depend on shared package modules.

`paths.py` is the only source of repository-level paths. Feature modules do not
derive the project root from their own location. Reporting path overrides are
configured through `reporting.configure_paths()`.
