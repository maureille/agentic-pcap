#!/usr/bin/env python3
"""Run benchmark matrices across prompt variants and reasoning modes."""

if __package__:
    from .agentic_pcap.matrix import main
else:
    from agentic_pcap.matrix import main

__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main())
