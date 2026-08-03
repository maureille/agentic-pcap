# Agentic LLMs for Network Attack Detection

> **Can a tool-using LLM agent independently investigate a raw network capture
> and identify an attack?**
>
> **Which packet-analysis queries will it choose, and can it remain effective
> when the same traffic is surrounded by much more background activity?**

This project evaluates whether a tool-using LLM can identify an attack directly
from a raw packet capture and how its investigation changes under heavier
benign background traffic. Each investigation starts with a PCAP path and
generic descriptions of 11 possible attacks. The model receives no precomputed
packet features or traffic summary.

## Benchmark at a glance

```mermaid
flowchart TB
    low["Low background<br/>11 attack captures + 11 benign captures"] --> matrix
    high["Generated high background<br/>11 attack captures + 11 benign captures"] --> matrix
    prompts["6 prompt variants<br/>generic labels and observable descriptions"] --> matrix
    configurations["18 model/reasoning configurations"] --> matrix

    matrix["44 PCAPs × 6 prompts × 18 configurations<br/>4,752 completed investigations"]
    matrix -->|"PCAP path; no precomputed features"| agent["Tool-using OpenCode agent"]

    agent -->|"selects a query"| tools["Packet-analysis and shell tools"]
    tools -->|"returns observations"| agent

    agent --> decision["One capture-level decision"]
    agent --> trace["Complete investigation trajectory"]
    decision --> results["Scoring and aggregate results"]
    trace --> dashboard["Session dashboard"]
```

## Data and results

| Resource | Contents |
|---|---|
| [Hugging Face dataset and artifact page](https://huggingface.co/datasets/maureille/agentic-pcap) | Canonical release with the 44 PCAPs, all 4,752 investigation trajectories, prompt variants, model configurations, aggregate results, licensing information, and citation metadata |
| [Interactive results portal](https://maureille.github.io/agentic-pcap/) | Result tables, seven study figures, model comparisons, and the complete session dashboard |

This repository contains the MIT-licensed implementation and reproduction
workflow. The accompanying manuscript by Matthieu Aureille and Jan Fesl has
been submitted for peer review; a public link will be added when available.

## Dataset coverage

| Traffic condition | Capture composition |
|---|---|
| Low background | Scenario traffic and normal testbed idle activity, without generated background traffic |
| Generated high background | The same type of scenario combined with substantially more automatically generated benign traffic |

Each condition contains 11 attack captures and 11 benign captures. Every
capture has one fixed expected output.

### Attack classes

The table provides a reader-facing interpretation of the generic benchmark
labels. Underlying attack names, scan names, and tool names were not shown to
the LLM. Prompts used only `Attack 1` through `Attack 11` and described
observable traffic characteristics.

In the generated prompt files, “anonymized attacks” means that attack names
were replaced by generic labels; the packet data itself was not anonymized.

| Benchmark label | Indicative underlying class (not shown to the LLM) |
|---|---|
| Attack 1 | TCP ACK flood using IP fragmentation |
| Attack 2 | ARP spoofing |
| Attack 3 | DNS flood |
| Attack 4 | FIN scan |
| Attack 5 | ICMP fragmentation flood |
| Attack 6 | NULL scan |
| Attack 7 | TCP SYN port scan (`nmap -sS`) |
| Attack 8 | Slowloris |
| Attack 9 | UDP fragmentation flood |
| Attack 10 | UDP scan |
| Attack 11 | Xmas scan |

## Repository guide

| Goal | Start here |
|---|---|
| Reproduce the benchmark | [`RUNBOOK.md`](RUNBOOK.md) |
| Understand the implementation | [`scripts/README.md`](scripts/README.md) |
| Inspect benchmark configuration and prompt variants | [`config/`](config/) and [`prompts/`](prompts/) |
| Review model, software, testbed, and parser metadata | [`reproducibility/`](reproducibility/) and [`vllm_parsers/`](vllm_parsers/) |
| Explore generated figures and dashboards | [`docs/`](docs/) |

## Implementation flow

```mermaid
flowchart LR
    entry["scripts/*.py<br/>command-line entry points"] --> benchmark["benchmark/<br/>execute · schedule · resume"]
    entry --> reporting["reporting/<br/>score · aggregate · publish"]
    entry --> orchestration["orchestration/<br/>optional remote model lifecycle"]

    sources["config/ · prompts/ · PCAP workspaces"] --> benchmark
    orchestration --> benchmark
    benchmark --> artifacts["Retained run artifacts"]
    artifacts --> reporting
    reporting --> outputs["CSVs · figures · dashboards"]
```

Shared path, workspace, OpenCode, rendering, and result utilities live directly
under `scripts/agentic_pcap/`. The complete internal module map is documented
in [`scripts/README.md`](scripts/README.md).

## Reproduce the benchmark

The Python implementation uses only the standard library. Live investigations
also require OpenCode, TShark, `tcpdump`, common Unix tools, the PCAP
workspaces, and a configured model provider.

> [!WARNING]
> The agent executes unrestricted shell commands. Run it only in an isolated
> container or disposable virtual machine.

Follow the [fresh-machine execution guide](RUNBOOK.md) for Debian/Ubuntu setup,
hardware-specific vLLM configuration, execution, recovery, and dashboard
generation. Historical launch commands document the study environment;
`config/benchmark_orchestrator.local.json` is the template for a new machine.

No sampling or seed override was applied. Exact runtime metadata is retained
under [`reproducibility/`](reproducibility/), and prebuilt sessions and
dashboards are available from the canonical Hugging Face release.

## Citation

If you use this benchmark, please cite the
[Hugging Face dataset](https://huggingface.co/datasets/maureille/agentic-pcap)
and reference this
[GitHub code repository](https://github.com/maureille/agentic-pcap).

**Suggested dataset citation**

> M. Aureille and J. Fesl, “Agentic LLMs for Network Attack Detection,”
> version 1.0.0, Hugging Face dataset, 2026. [Online]. Available:
> https://huggingface.co/datasets/maureille/agentic-pcap

**BibTeX**

```bibtex
@misc{aureille2026agentic,
  author       = {Matthieu Aureille and Jan Fesl},
  title        = {Agentic LLMs for Network Attack Detection},
  year         = {2026},
  howpublished = {Hugging Face dataset},
  note         = {Version 1.0.0},
  url          = {https://huggingface.co/datasets/maureille/agentic-pcap}
}
```

Machine-readable software citation metadata for this repository is available
in `CITATION.cff`.

## License

This project uses separate licenses for its software and data components:

| Component | License | Coverage |
|---|---|---|
| Software | [MIT](LICENSE) | Benchmark, orchestration, scoring, prompt-generation, dashboard-generation, and GitHub Pages presentation code |
| Mirrored Gemma 4 templates | [Apache 2.0](LICENSES/Apache-2.0.txt) | The two third-party Jinja templates under `vllm_parsers/`; immutable sources and hashes are recorded in [`vllm_parsers/README.md`](vllm_parsers/README.md) |
| Dataset and experimental artifacts | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | PCAPs, capture metadata, attack descriptions, submitted prompts, sessions, decisions, tables, figures, and embedded benchmark data; the complete license is provided with the [Hugging Face dataset](https://huggingface.co/datasets/maureille/agentic-pcap) |

### Attribution and redistribution

Reuse, redistribution, modification, and commercial use of the dataset and
experimental artifacts are permitted under CC BY 4.0. When sharing the
dataset or a modified version, credit Matthieu Aureille and Jan Fesl, link to
the canonical Hugging Face release and the CC BY 4.0 license, and indicate
whether changes were made. Unofficial mirrors and derivative releases should
be clearly identified as such and link back to the canonical release.

The MIT-licensed software may also be used, modified, redistributed, and sold.
Copies or substantial portions of the software must retain the copyright and
MIT license notice.

Across `docs/`, the HTML/CSS/JavaScript presentation software is covered by
MIT, while the investigation records, metrics, tables, and figures embedded in
the pages remain covered by CC BY 4.0.

Copyright © 2026 Matthieu Aureille and Jan Fesl.
