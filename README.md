# Agentic LLMs for Network Attack Detection

> **Can a tool-using LLM agent independently investigate a raw network capture
> and identify an attack?**
>
> **Which packet-analysis queries will it choose, and can it remain effective
> when the same traffic is surrounded by much more background activity?**

This project evaluates autonomous network-traffic investigation with agentic
LLMs. Given only the path to a packet-capture (PCAP) file and natural-language
descriptions of 11 possible attacks, an OpenCode agent selects and executes its
own packet-analysis queries, adapts them to successive observations, and
returns one capture-level decision. The model receives no precomputed packet
features or traffic summary.

## Start with the complete research release

The
[**Hugging Face dataset and artifact page**](https://huggingface.co/datasets/maureille/agentic-pcap)
is the canonical project page. It provides the complete experimental
description, 44 PCAPs, all 4,752 recorded investigations, prompt variants,
model configurations, aggregate results, licensing information, and citation
metadata.

This GitHub repository focuses on the MIT-licensed implementation and
reproduction workflow. For the paper-facing result tables, figures, and
session dashboard, start from the
[GitHub Pages results portal](https://maureille.github.io/agentic-pcap/).

The benchmark compares two traffic conditions:

- **Low background traffic:** captures contain only the scenario traffic and
  the testbed's normal idle activity. No extra background traffic is generated.
- **Generated high background traffic:** the same type of scenario is combined
  with substantially more automatically generated benign traffic.

Each condition contains 11 attack captures and 11 benign captures.

**44 PCAPs · 11 attack classes · 6 prompt variants · 18 model/reasoning
configurations · 4,752 complete agent investigations**

The release preserves complete investigation trajectories, not only final
predictions, so that query selection, tool use, observations, prompt guidance,
failure modes, and token consumption can be examined.

## Explore the results

The
[GitHub Pages results portal](https://maureille.github.io/agentic-pcap/)
is the single web entry point for the interactive version of the paper
results and the full 4,752-session dashboard. It presents the result tables,
all seven paper figures, model comparisons, and links to the detailed session
explorer without requiring a download.

The accompanying research paper by Matthieu Aureille and Jan Fesl is currently
being prepared for publication and will be available soon. A link will be
added here as soon as the public version is released.

## Repository contents

| Path | Contents |
|---|---|
| `config/` | Capture labels, study settings, and the generic local orchestration template |
| `docker/` | Kali rolling image with the packet-analysis and agent tools |
| `docs/` | GitHub Pages landing page, interactive paper results, figures, and session dashboard |
| `prompts/` | The six prompt variants used in the study |
| `scripts/*.py` | Stable command-line entry points |
| `scripts/agentic_pcap/` | Benchmark, session, reporting, and orchestration implementation |
| `reproducibility/` | Recorded software, model, and testbed metadata |
| `vllm_parsers/` | Pinned third-party Gemma 4 chat-template mirrors |
| `LICENSES/` | License texts for redistributed third-party files |
| `pyproject.toml` | Python formatting and lint configuration |
| `opencode.json` | Example OpenCode provider configuration |
| `RUNBOOK.md` | Fresh Debian/Ubuntu setup and execution guide |

The generated prompt files are retained exactly as used in the experiment. In
that text, “anonymized attacks” means that attack names were hidden behind
generic labels; it does not refer to packet-data anonymization.

## Architecture

The files directly under `scripts/` are small command-line entry points. The
benchmark logic is organized into focused modules under
`scripts/agentic_pcap/`.

```text
configuration + prompts + one PCAP path
                  ↓
          benchmark runner
                  ↓
   workspace - OpenCode - session export
                  ↓
       retained run artifacts
                  ↓
       scoring and reporting
                  ↓
          CSVs + dashboards
```

| Modules | Responsibility |
|---|---|
| `runs`, `workspace` | Capture mappings, prompt injection, managed paths, and cleanup |
| `opencode`, `session_render` | OpenCode processes, session recovery, final answers, and retained HTML/Markdown exports |
| `matrix`, `results` | Execution, parallel scheduling, repair/resume, scoring, and batch metadata |
| `reporting`, `dashboard`, `variant_report` | Aggregate metrics, CSV output, and self-contained dashboards |
| `orchestration_config`, `orchestration_remote`, `orchestration` | Typed configuration, SSH/vLLM lifecycle, queue state, and interactive execution |

`scripts/orchestrate_benchmarks.py` is optional and is used when remote vLLM
servers need to be started and stopped around benchmark batches. Capture labels
are defined in `config/benchmark_runs.csv`; the exact prompt text is generated
by `prompts/prompt_variants.py`. The committed `docs/index.html` is the
short project landing page. `docs/results/` contains the interactive
paper-results companion, while `docs/dashboard/` contains the self-contained
dashboard generated from the complete released sessions.

## Setup and execution

The Python benchmark implementation uses only the standard library. Live
investigations additionally require OpenCode, TShark, `tcpdump`, common Unix
tools, the 44 PCAP workspaces, and at least one configured model provider.

The agents execute unrestricted shell commands. Run them only in an isolated
container or disposable virtual machine, never in a personal working
directory.

The historical vLLM launch commands record the study environment and are not
portable deployment presets. The file
`config/benchmark_orchestrator.local.json` provides a generic starting
template without fixed GPU counts or memory values. Before starting a local
model, replace its explicit `REPLACE_*` values for the actual accelerator,
VRAM, driver, model weights, and installed vLLM release. The two referenced
Gemma 4 templates are mirrored under `vllm_parsers/`.

The complete, copyable Debian/Ubuntu procedure, including Docker, the Kali
container, PCAP download and verification, dedicated SSH access, hardware
adaptation, one-model validation, orchestration, recovery, and dashboard
generation is in the [fresh-machine execution guide](RUNBOOK.md).

The released sessions, final answers, and prebuilt dashboards are available on
Hugging Face under `artifacts/primary_runs/`.

## Experimental protocol

- 44 PCAPs: 22 attack and 22 benign captures;
- low and generated high background-traffic conditions;
- 11 attack classes presented under generic labels;
- six prompt variants;
- one fixed expected output per capture;
- 4,752 completed investigations across the 18 configurations reported in the
  accompanying study.

No sampling or seed override was applied; each runtime or provider used its
recorded default configuration. Exact model and environment information is
retained under `reproducibility/`.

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

- **Software - MIT.** The benchmark runner, orchestration and scoring scripts,
  prompt-generation code, dashboard-generation code, and GitHub Pages
  presentation software are licensed under the MIT License. See `LICENSE` for
  the complete terms.
- **Mirrored chat templates - Apache 2.0.** The two third-party Gemma 4 Jinja
  templates under `vllm_parsers/` retain their upstream Apache-2.0 license and
  are outside this repository's MIT grant. Their immutable sources and hashes
  are recorded in `vllm_parsers/README.md`; the license text is in
  `LICENSES/Apache-2.0.txt`.
- **Dataset and experimental artifacts - CC BY 4.0.** The PCAP files, capture
  metadata, natural-language attack descriptions, submitted prompt content,
  recorded agent sessions, final decisions, aggregate result tables, figures,
  and benchmark data embedded in the GitHub Pages site are licensed under the
  [Creative Commons Attribution 4.0 International License](https://creativecommons.org/licenses/by/4.0/).
  The complete dataset license is provided with the
  [Hugging Face dataset](https://huggingface.co/datasets/maureille/agentic-pcap).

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
