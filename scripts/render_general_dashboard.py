#!/usr/bin/env python3
"""Build benchmark CSV metrics and dashboards from run artifacts."""

if __package__:
    from .agentic_pcap.reporting import main, rebuild_outputs, score_answer
else:
    from agentic_pcap.reporting import main, rebuild_outputs, score_answer

__all__ = ["main", "rebuild_outputs", "score_answer"]


if __name__ == "__main__":
    raise SystemExit(main())
