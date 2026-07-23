#!/usr/bin/env python3
"""Run the interactive benchmark orchestrator."""

if __package__:
    from .agentic_pcap.orchestration import main
else:
    from agentic_pcap.orchestration import main


if __name__ == "__main__":
    raise SystemExit(main())
