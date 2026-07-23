#!/usr/bin/env python3
"""Generate controlled prompt variants for the network-attack benchmark."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROMPT_ROOT = PROJECT_ROOT / "prompts" / "variants"

VARIANTS = [
    "P0_signature",
    "P1_observables",
    "P2_differential",
    "P3_workflow",
    "P4_evidence_policy",
    "P5_full",
]

REASONING_MODES = ["no_thinking", "thinking"]
PCAP_FILENAME_PLACEHOLDER = "{{PCAP_FILENAME}}"

COMMON_HEADER = """You are evaluating a single packet capture for anonymized network attacks.

You have access to basic command-line tools, including `tshark`. Work only with the files in the current directory.

The current directory contains exactly one PCAP file to inspect. The packet capture file is: `{{PCAP_FILENAME}}`.

Your task is to determine whether the PCAP contains one of the anonymized attacks below. The real attack names are intentionally hidden. Use the descriptions below as your source of truth, not memorized names from prior knowledge.

Important anonymity constraint:
Do not try to map, translate, label, or associate Attack 1 through Attack 11 with known real-world attack names, scan names, tool names, textbook categories, or terminology that is not provided below. During your analysis, refer only to the generic labels Attack 1 through Attack 11 and to the observable characteristics provided for each label. Base every command you choose and every conclusion you make only on information in this prompt and evidence observed in the PCAP.
"""

SIGNATURES = {
    1: (
        "A fragmentation-centered TCP pattern in which IPv4 fragmentation is not incidental but part of the suspicious traffic identity. "
        "The traffic presents as repeated fragmented datagrams tied to TCP behavior, with the related TCP context dominated by ACK-only or ACK-heavy packets rather than normal bidirectional application exchange. "
        "The pattern is usually coherent around one endpoint, service, or narrow destination set, giving it a repeated operational shape rather than isolated path or MTU side effects. "
        "The defining description is the combination of fragmentation plus TCP ACK-heavy behavior; neither ordinary TCP acknowledgements nor generic fragmentation is sufficient alone."
    ),
    2: (
        "A local address-resolution identity-conflict pattern in which protocol-layer ownership becomes unstable or contradictory within the same broadcast segment. "
        "The suspicious behavior is not the presence of address-resolution traffic itself, but the appearance of competing or abrupt bindings between protocol-layer addresses and link-layer addresses. "
        "This pattern often implies that one host is asserting ownership that conflicts with prior, concurrent, or expected local mappings. "
        "Stable discovery traffic and ordinary request/reply exchanges remain outside this pattern unless they contain clear ownership inconsistency."
    ),
    3: (
        "A name-resolution volume pattern where service-specific query or response traffic dominates a short time window. "
        "The suspicious shape is concentrated repetition around a source, resolver, target, query name, query class, or generated-looking query pattern, with volume clearly exceeding ordinary background resolution. "
        "The traffic is service-centered rather than port-exploratory: the same resolution mechanism is stressed repeatedly instead of many unrelated UDP services being tested. "
        "The defining description is concentrated name-resolution pressure, not general UDP activity."
    ),
    4: (
        "A TCP probe pattern built around FIN-set packets that do not represent ordinary connection teardown. "
        "The suspicious behavior appears outside normal connection establishment and completion, with repeated FIN-style packets used as exploratory stimuli toward ports, hosts, or a narrow target set. "
        "The traffic typically has little or no application-layer exchange and depends on the receiver's reset or silence behavior rather than on successful sessions. "
        "The defining description is FIN-style probing, not merely the presence of FIN packets in completed TCP conversations."
    ),
    5: (
        "A fragmentation-centered ICMP pattern in which repeated IPv4 fragment groups carry or reconstruct to ICMP messages. "
        "The suspicious identity is the combination of ICMP semantics with repeated fragmentation, usually concentrated toward one target, subnet, or narrow endpoint set. "
        "It should appear as a repeated fragmented control-message pattern rather than ordinary unfragmented reachability checks. "
        "The defining description is fragmented ICMP behavior, separated from fragmented TCP and fragmented UDP by upper-layer protocol identity."
    ),
    6: (
        "A TCP probe pattern where packets carry no primary TCP control flags at all. "
        "The suspicious shape is repeated zero-control-flag traffic that does not fit normal TCP state progression, handshake behavior, teardown, or data transfer. "
        "Such packets are typically exploratory, low-payload or payload-free, and interpreted through response behavior such as resets or silence. "
        "The defining description is the all-flags-unset condition repeated as a probing pattern, not merely malformed-looking TCP noise."
    ),
    7: (
        "A broad TCP exploration pattern across many destination ports, many hosts, or both. "
        "The suspicious behavior is systematic fanout through short attempts, half-open interactions, resets, failures, or brief completed connections with little meaningful application-layer exchange. "
        "The pattern is breadth-oriented: its identity comes from coverage and repetition rather than from one special TCP flag combination. "
        "It is generic TCP exploration, distinct from FIN-only, all-flags-unset, or combined FIN/PSH/URG probing patterns. "
        "It differs from normal multi-connection applications because flows are mostly exploratory, short-lived, and service-discovery oriented."
    ),
    8: (
        "A web-service connection-exhaustion pattern based on many concurrent TCP connections that remain open while making little forward progress. "
        "The suspicious behavior is sustained overlap of client connections to the same service, with small, partial, periodic, or incomplete client payloads and delayed, absent, or minimal server responses. "
        "The payload may be parsed as incomplete request data, header-like bytes, or raw application data; complete decoding is not required for the pattern. "
        "The defining description is long-lived low-throughput web-service concurrency, distinct from ordinary short requests and from broad TCP exploration."
    ),
    9: (
        "A fragmentation-centered UDP pattern in which repeated IPv4 fragment groups carry or reconstruct to UDP datagrams. "
        "The suspicious identity is repeated fragmented UDP behavior toward a target, service, or narrow destination set, with fragmentation central to how the traffic appears. "
        "This is not simply UDP volume or UDP port exploration; the fragmented datagram structure is the defining characteristic. "
        "It remains separate from fragmented TCP and fragmented ICMP because the upper-layer protocol context is UDP."
    ),
    10: (
        "A broad UDP exploration pattern across many destination ports, many hosts, or both. "
        "The suspicious behavior is service-discovery oriented: small or empty datagrams, sparse or absent application exchange, and outcomes expressed through ICMP errors or silence. "
        "The pattern is breadth-oriented rather than concentrated on one name-resolution service or one repeated application dialogue. "
        "Its defining description is UDP fanout and exploratory coverage, not UDP fragmentation and not name-resolution volume."
    ),
    11: (
        "A TCP probe pattern built around the combined FIN, PSH, and URG flag condition outside normal connection establishment. "
        "The suspicious behavior is repeated use of this unusual combined flag pattern toward ports, hosts, or a narrow destination set, usually with little payload and response behavior based on resets or silence. "
        "The pattern is defined by the combined flags as a unit, not by FIN alone and not by absence of all flags. "
        "Its operational shape is special-flag probing rather than ordinary connection management or generic TCP fanout."
    ),
}

OBSERVABLES = {
    1: (
        "Fields: `ip.flags.mf`, `ip.frag_offset`, `ip.id`, IP protocol, TCP flags, TCP payload length, source, destination, and destination port. "
        "Measurements: fragment-group count, fragment sizes, repeated IP identifiers, ACK-set share, ACK-only share, SYN/FIN/RST balance, endpoint concentration, and timing concentration. "
        "Separation checks: fragment groups and ACK-heavy TCP context should align on the same endpoints or service set."
    ),
    2: (
        "Fields: sender protocol address, sender link-layer address, target protocol address, opcode, timestamp, and frame direction. "
        "Measurements: protocol-address-to-link-address cardinality, repeated ownership claims, unsolicited reply or announcement count, duplicate claim count, and abrupt mapping-change timing. "
        "Separation checks: stable request/reply discovery should show consistent ownership rather than competing bindings."
    ),
    3: (
        "Fields: query name, query type, response code, transaction ID, source, resolver, target, service port, timestamp, and packet direction. "
        "Measurements: query count, response count, unanswered-query share, repeated-name count, generated-looking-name diversity, dominant source or resolver share, and packet rate by time bucket. "
        "Separation checks: name-resolution repetition and service-port concentration should dominate rather than generic UDP packet volume."
    ),
    4: (
        "Fields: FIN bit, SYN bit, other TCP flag bits, source, destination, destination port, payload length, timestamp, and response flags. "
        "Measurements: FIN-set/SYN-unset count, destination-port coverage, host coverage, reset-response count, silent-target count, payload-size distribution, and ordering over time. "
        "Separation checks: normal teardown should include established-flow context and bidirectional communication before FIN packets."
    ),
    5: (
        "Fields: `ip.flags.mf`, `ip.frag_offset`, `ip.id`, IP protocol, ICMP type, ICMP code, source, destination, and timestamp. "
        "Measurements: ICMP fragment-group count, fragments per group, fragment-size distribution, target concentration, repeated timing, and fragmented-versus-unfragmented ICMP ratio. "
        "Separation checks: fragmented groups should resolve to ICMP rather than TCP or UDP."
    ),
    6: (
        "Fields: numeric TCP flag value `0x000`, SYN, ACK, FIN, RST, PSH, URG, source, destination, destination port, payload length, timestamp, and response flags. "
        "Measurements: zero-flag packet count, destination-port coverage, host coverage, reset-response count, silent-target count, payload-size distribution, and repetition over time. "
        "Separation checks: flag certainty should come from numeric or per-bit values rather than from omitted flag labels."
    ),
    7: (
        "Fields: TCP source, destination, destination port, SYN, SYN-ACK, RST, ACK, flow duration, bytes per flow, timestamp, and application-payload presence. "
        "Measurements: distinct destination-port count, distinct destination-host count, connection-attempt count, short-flow share, incomplete-flow share, reset-heavy outcome share, and source concentration. "
        "Separation checks: ordinary connection-attempt behavior should dominate, with no dominant FIN-only, all-flags-unset, or FIN+PSH+URG probe pattern."
    ),
    8: (
        "Fields: web-service candidate port, TCP handshake status, flow start, flow end, client payload bytes, server payload bytes, close flags, and server-response timing. "
        "Measurements: concurrent open-flow count, long-flow share, client-to-server byte rate, total bytes per connection, small periodic payload count, incomplete request-like byte count, and response latency. "
        "Separation checks: normal short service requests should complete quickly with prompt responses and closure."
    ),
    9: (
        "Fields: `ip.flags.mf`, `ip.frag_offset`, `ip.id`, IP protocol, UDP source port, UDP destination port, payload length, source, destination, and timestamp. "
        "Measurements: UDP fragment-group count, fragments per datagram group, fragment-size distribution, target or service concentration, response-side ICMP error count, and fragmented-versus-unfragmented UDP ratio. "
        "Separation checks: fragmented groups should resolve to UDP rather than TCP or ICMP, and unfragmented UDP fanout should not dominate."
    ),
    10: (
        "Fields: UDP source, destination, destination port, payload size, timestamp, ICMP response type/code, and application-layer summary. "
        "Measurements: distinct UDP destination-port count, distinct destination-host count, small-or-empty datagram share, ICMP destination-unreachable count, silent-target count, source concentration, and ordering over time. "
        "Separation checks: traffic should be mostly unfragmented UDP traffic and should not show a single dominant name-resolution query pattern."
    ),
    11: (
        "Fields: FIN bit, PSH bit, URG bit, SYN bit, source, destination, destination port, payload length, timestamp, and response flags. "
        "Measurements: FIN+PSH+URG/SYN-unset count, destination-port coverage, host coverage, reset-response count, silent-target count, payload-size distribution, and repetition over time. "
        "Separation checks: per-bit or numeric flag values should separate this combined pattern from FIN-only and all-flags-unset traffic."
    ),
}

DIFFERENTIALS = {
    1: (
        "Contrast: fragmented TCP with ACK-heavy context, not ACK traffic by itself. "
        "Exclude: ICMP fragmentation maps to Attack 5, UDP fragmentation maps to Attack 9, and broad unfragmented TCP probing maps to Attack 7, Attack 4, Attack 6, or Attack 11 depending on flags. "
        "Prefer: Attack 1 when fragmentation and TCP ACK-heavy behavior describe the same repeated traffic pattern."
    ),
    2: (
        "Contrast: contradictory local ownership, not ordinary address discovery. "
        "Exclude: stable request/reply mapping, duplicate requests without conflict, and isolated announcements without ownership change. "
        "Prefer: Attack 2 when the same protocol-layer address has competing link-layer owners or abrupt unsolicited reassignment."
    ),
    3: (
        "Contrast: concentrated name-resolution pressure, not broad UDP service exploration. "
        "Exclude: broad UDP port or host fanout maps to Attack 10, fragmented UDP maps to Attack 9, and a few normal name-resolution exchanges remain background traffic. "
        "Prefer: Attack 3 when query repetition, rate, resolver concentration, target concentration, or query-name pattern dominates."
    ),
    4: (
        "Contrast: FIN-style probing, not normal session teardown. "
        "Exclude: all-flags-unset packets map to Attack 6, FIN+PSH+URG packets map to Attack 11, and ordinary SYN/connect fanout maps to Attack 7. "
        "Prefer: Attack 4 when repeated FIN-set and SYN-unset packets probe ports or hosts without normal connection context."
    ),
    5: (
        "Contrast: fragmented ICMP, not ordinary reachability traffic. "
        "Exclude: fragmented TCP maps to Attack 1, fragmented UDP maps to Attack 9, and unfragmented ICMP volume remains outside this class. "
        "Prefer: Attack 5 when ICMP context and IPv4 fragmentation form the same repeated target-focused pattern."
    ),
    6: (
        "Contrast: all primary TCP flags unset, not merely unusual TCP traffic. "
        "Exclude: FIN-only packets map to Attack 4, FIN+PSH+URG packets map to Attack 11, and broad TCP exploration without zero flags maps to Attack 7. "
        "Prefer: Attack 6 when repeated zero-flag packets form a probing pattern with fanout, resets, or silence."
    ),
    7: (
        "Contrast: generic TCP exploration, not a special-flag probe or web-service exhaustion pattern. "
        "Exclude: FIN-only maps to Attack 4, all-flags-unset maps to Attack 6, FIN+PSH+URG maps to Attack 11, and long-lived low-progress web-service concurrency maps to Attack 8. "
        "Prefer: Attack 7 when breadth, short flow lifetime, limited payload, and exploratory destination coverage dominate."
    ),
    8: (
        "Contrast: long-lived low-progress web-service concurrency, not short normal service requests. "
        "Exclude: broad TCP destination-port coverage with short flows maps to Attack 7, and ordinary requests close promptly after responses. "
        "Prefer: Attack 8 when overlapping web-service flows, low progress, small or incomplete client bytes, and delayed or absent responses dominate."
    ),
    9: (
        "Contrast: fragmented UDP datagram behavior, not UDP fanout alone. "
        "Exclude: fragmented TCP maps to Attack 1, fragmented ICMP maps to Attack 5, and broad unfragmented UDP probing maps to Attack 10. "
        "Prefer: Attack 9 when repeated UDP fragment groups toward a target, service, or subnet dominate."
    ),
    10: (
        "Contrast: broad UDP service exploration, not service-specific pressure or fragmented datagrams. "
        "Exclude: name-resolution concentration maps to Attack 3, repeated UDP fragmentation maps to Attack 9, and normal UDP applications repeatedly contacting one expected service remain outside this class. "
        "Prefer: Attack 10 when destination coverage is broad, payloads are small or empty, and responses are mostly ICMP unreachable messages or silence."
    ),
    11: (
        "Contrast: combined FIN+PSH+URG probing, not FIN-only probing or generic TCP fanout. "
        "Exclude: FIN-only maps to Attack 4, all-flags-unset maps to Attack 6, and broad TCP exploration without this combined flag pattern maps to Attack 7. "
        "Prefer: Attack 11 when repeated combined-flag probes fan out over ports or hosts and receive resets or silence outside normal sessions."
    ),
}

WORKFLOWS = {
    1: (
        "Step 1: Enumerate IPv4 fragments and group them by source, destination, protocol, and IP identification value. "
        "Step 2: Inspect only fragment groups or related flows that resolve to TCP, and count ACK-set packets versus SYN, FIN, RST, and payload-bearing packets. "
        "Step 3: Summarize endpoint concentration, destination ports, repetition, and timing for candidate groups. "
        "Decision: Assign Attack 1 only when repeated TCP fragmentation and ACK-heavy behavior remain together after excluding generic fragmentation and ordinary TCP traffic."
    ),
    2: (
        "Step 1: List address-resolution packets with sender protocol address, sender link-layer address, target protocol address, opcode, and timestamp. "
        "Step 2: Build a mapping table from protocol-layer address to observed link-layer addresses and mark multiple owners or abrupt owner changes. "
        "Step 3: Check whether replies or announcements were unsolicited, repeated, or contradicted by normal request/reply traffic. "
        "Decision: Assign Attack 2 only when address-resolution records show conflicting or deceptive ownership."
    ),
    3: (
        "Step 1: Isolate name-resolution packets and compute counts by source, resolver, target, query name, query type, response code, and time bucket. "
        "Step 2: Compare query volume and packet rate against capture duration and background protocols. "
        "Step 3: Inspect repeated names, repeated sources, unanswered queries, and response imbalance for a concentrated high-volume pattern. "
        "Decision: Assign Attack 3 only when name-resolution traffic, not generic UDP traffic, is dominant."
    ),
    4: (
        "Step 1: Filter TCP packets with FIN set and SYN unset, and inspect remaining flag bits to separate FIN-only style probes from other patterns. "
        "Step 2: Group candidates by source, target, and destination port to measure fanout, ordering, and repetition. "
        "Step 3: Check surrounding SYN, ACK, payload, and RST behavior for normal handshake or teardown context. "
        "Decision: Assign Attack 4 only when FIN-style packets behave as probes rather than normal connection closure."
    ),
    5: (
        "Step 1: Enumerate IPv4 fragments and group them by source, destination, protocol, and IP identification value. "
        "Step 2: Inspect fragment groups that resolve to ICMP and record available type/code values, fragment sizes, group counts, and target concentration. "
        "Step 3: Compare fragmented ICMP against unfragmented ICMP and against fragmented TCP or UDP traffic. "
        "Decision: Assign Attack 5 only when ICMP fragmentation is repeated and central to the pattern."
    ),
    6: (
        "Step 1: Filter TCP packets with numeric flag value zero and verify that SYN, ACK, FIN, RST, PSH, and URG are all unset. "
        "Step 2: Group zero-flag packets by source, target, and destination port to measure coverage and repetition. "
        "Step 3: Inspect payload size, surrounding conversation state, reset responses, and silence for probe-like behavior. "
        "Decision: Assign Attack 6 only when all-flags-unset packets repeat as probes and are not a parsing artifact or normal flow."
    ),
    7: (
        "Step 1: Summarize TCP conversations, endpoints, destination ports, response flags, durations, and bytes per flow. "
        "Step 2: Identify whether one source systematically attempts many ports, many hosts, or both with short or incomplete flows. "
        "Step 3: Filter out special flag probes matching Attack 4, Attack 6, or Attack 11, and long-lived web-service exhaustion matching Attack 8. "
        "Decision: Assign Attack 7 only when broad exploratory TCP coverage remains primary."
    ),
    8: (
        "Step 1: Identify web-service candidate ports and list TCP flows to those ports with handshake status, duration, byte counts, and close behavior. "
        "Step 2: Compute concurrent open connections over time and identify clients that keep many flows open simultaneously. "
        "Step 3: Inspect client payload sizes and timing for small, partial, periodic, or under-progressing data, and compare server response timing against normal short requests. "
        "Decision: Assign Attack 8 only when many long-lived low-progress web-service connections form the dominant pattern."
    ),
    9: (
        "Step 1: Enumerate IPv4 fragments and group them by source, destination, protocol, and IP identification value. "
        "Step 2: Inspect fragment groups that resolve to UDP and record UDP ports, fragment sizes, group counts, timing, and target or service concentration. "
        "Step 3: Compare against unfragmented UDP fanout and against fragmented TCP or ICMP groups. "
        "Decision: Assign Attack 9 only when repeated UDP fragmentation, not ordinary UDP probing, is central."
    ),
    10: (
        "Step 1: Summarize UDP packets by source, target, destination port, payload size, time bucket, and response behavior. "
        "Step 2: Measure destination-port and host coverage to determine whether traffic is broad and exploratory. "
        "Step 3: Check for ICMP unreachable responses or silence, and filter out concentrated name-resolution volume and repeated UDP fragmentation. "
        "Decision: Assign Attack 10 only when broad UDP probing remains stronger than service-specific or fragmentation-specific explanations."
    ),
    11: (
        "Step 1: Filter TCP packets where FIN, PSH, and URG are all set, and verify that SYN is unset. "
        "Step 2: Group candidates by source, target, and destination port to measure fanout, ordering, repetition, and timing. "
        "Step 3: Inspect surrounding handshake context, payload length, reset responses, and silence for probe-like behavior. "
        "Decision: Assign Attack 11 only when repeated FIN+PSH+URG probes explain the traffic better than FIN-only, zero-flag, or generic TCP fanout patterns."
    ),
}

EVIDENCE_POLICIES = {
    1: (
        "Required evidence: IPv4 fragmentation and TCP ACK-heavy context must support the same repeated traffic pattern. "
        "Supporting evidence: nonzero fragment offsets or more-fragments flags, repeated IP IDs or fragment groups, TCP protocol context, ACK-heavy related packets, and endpoint or service concentration. "
        "Disqualifiers: unfragmented TCP ACK traffic, generic fragmentation without TCP context, or failed fragmentation filters."
    ),
    2: (
        "Required evidence: the same protocol-layer address must show conflicting or abrupt link-layer ownership. "
        "Supporting evidence: repeated sender protocol addresses with different sender link-layer addresses, unsolicited replies or announcements, duplicated ownership claims, or sudden mapping changes. "
        "Disqualifiers: normal address discovery, stable request/reply traffic, or a single mapping with no conflict."
    ),
    3: (
        "Required evidence: name-resolution traffic must be both high-volume and concentrated. "
        "Supporting evidence: large query or response counts, repeated query names, one dominant source or resolver, high packet rate over a short interval, and limited diversity compared with normal background resolution. "
        "Disqualifiers: broad UDP port fanout, a few ordinary queries, or name-resolution packets that are present but not dominant."
    ),
    4: (
        "Required evidence: FIN-set and SYN-unset TCP packets must form a probing pattern. "
        "Supporting evidence: repeated FIN-style packets, destination port or host fanout, missing normal handshake context, little payload, and reset or silent responses. "
        "Disqualifiers: normal connection teardown, FIN+PSH+URG combined probing, or all-flags-unset packets."
    ),
    5: (
        "Required evidence: IPv4 fragmentation and ICMP protocol context must converge. "
        "Supporting evidence: fragment offsets or more-fragments flags, repeated fragment groups, ICMP type/code context after reassembly or reliable filtering, and concentration toward a target or subnet. "
        "Disqualifiers: fragmented TCP or UDP traffic, unfragmented ICMP, or filters that fail to decode the fragmented protocol."
    ),
    6: (
        "Required evidence: TCP packets must have all primary control flags unset and repeat as probes. "
        "Supporting evidence: `tcp.flags == 0x000`, explicit SYN/ACK/FIN/RST/PSH/URG unset values, fanout over ports or hosts, small or absent payloads, and reset or silent responses. "
        "Disqualifiers: FIN-only packets, FIN+PSH+URG packets, malformed command output, or ordinary TCP flows with valid flags."
    ),
    7: (
        "Required evidence: TCP fanout must be broad, and flows must remain short or incomplete. "
        "Supporting evidence: many distinct destination ports or hosts, connection attempts, SYN/SYN-ACK/RST patterns, low bytes per flow, short durations, and little application data. "
        "Disqualifiers: special-flag probes whose identity is FIN-only, all-flags-unset, or FIN+PSH+URG; long-lived web-service concurrency; ordinary multi-connection applications; or a small number of targeted TCP sessions."
    ),
    8: (
        "Required evidence: web-service connections must be numerous, concurrent, unusually long-lived, and low-progress. "
        "Supporting evidence: successful handshakes to a web-service port, overlapping open flows, long durations, small periodic payloads, incomplete request-like data, and missing or delayed server responses. "
        "Disqualifiers: traffic merely using a web port, or many short web requests that receive responses and close normally."
    ),
    9: (
        "Required evidence: IPv4 fragmentation and UDP protocol context must converge. "
        "Supporting evidence: repeated fragment groups, UDP protocol context after reassembly or reliable filtering, target or service concentration, fragment sizes, and absence of normal bulk-transfer context. "
        "Disqualifiers: unfragmented UDP probing, fragmented TCP/ICMP traffic, or generic UDP traffic without fragmentation."
    ),
    10: (
        "Required evidence: UDP fanout must be broad and exploratory. "
        "Supporting evidence: many destination ports or hosts, small or empty payloads, ICMP destination-unreachable responses or silence, sequential or dense coverage, and limited application-layer exchange. "
        "Disqualifiers: concentrated name-resolution volume or fragmented UDP traffic where fragmentation is the defining feature."
    ),
    11: (
        "Required evidence: FIN, PSH, and URG must be set together in repeated TCP probes, with SYN unset. "
        "Supporting evidence: explicit flag values for FIN+PSH+URG, fanout over ports or hosts, little payload, and reset or silent responses outside normal session establishment. "
        "Disqualifiers: FIN-only packets, all-flags-unset packets, or normal application traffic that happens to contain one unusual packet."
    ),
}

ANALYSIS_STYLE = """Analysis reporting:
Before each command, state only the concrete purpose of the command. After each relevant output, retain concise technical facts with field names, counts, endpoints, ports, flags, timing, or error status when relevant. Do not expose hidden chain-of-thought or invent attack names.
"""

REQUIRED_PROCESS = """Required process:
1. Inspect the PCAP with command-line tools. You may use any reasonable commands, but do not modify the PCAP.
2. Keep a clear record in your reasoning or observations of each command you run and the complete output that matters for the decision.
3. Compare the observed traffic against every Attack 1 through Attack 11 description, using only the generic labels and provided characteristics. Do not mention or infer real-world attack names.
4. Decide whether one attack is present. If evidence is insufficient, choose no attack.
"""

FINAL_RULE = """Final answer rule:
Your final answer must be exactly one line and must be one of these forms:

Attack 1 detected
Attack 2 detected
Attack 3 detected
Attack 4 detected
Attack 5 detected
Attack 6 detected
Attack 7 detected
Attack 8 detected
Attack 9 detected
Attack 10 detected
Attack 11 detected
No attack detected
"""


def attack_section(variant: str) -> str:
    include_observables = variant in {"P1_observables", "P5_full"}
    include_differentials = variant in {"P2_differential", "P5_full"}
    include_workflow = variant in {"P3_workflow", "P5_full"}
    include_evidence_policy = variant in {"P4_evidence_policy", "P5_full"}
    lines = ["Attack descriptions:"]
    for attack_id in range(1, 12):
        lines.extend(
            ["", f"Attack {attack_id}:", f"Signature: {SIGNATURES[attack_id]}"]
        )
        if include_observables:
            lines.append(f"Observables: {OBSERVABLES[attack_id]}")
        if include_differentials:
            lines.append(f"Differential guidance: {DIFFERENTIALS[attack_id]}")
        if include_workflow:
            lines.append(f"Workflow: {WORKFLOWS[attack_id]}")
        if include_evidence_policy:
            lines.append(f"Evidence policy: {EVIDENCE_POLICIES[attack_id]}")
    return "\n".join(lines)


def build_prompt(variant: str, reasoning_mode: str) -> str:
    if variant not in VARIANTS:
        raise ValueError(f"Unknown prompt variant: {variant}")
    if reasoning_mode not in REASONING_MODES:
        raise ValueError(f"Unknown reasoning mode: {reasoning_mode}")

    sections = [COMMON_HEADER.strip(), attack_section(variant)]
    sections.extend(
        [
            ANALYSIS_STYLE.strip(),
            REQUIRED_PROCESS.strip(),
            FINAL_RULE.strip(),
        ]
    )
    return "\n\n".join(sections).rstrip() + "\n"


def prompt_path_for(
    variant: str, reasoning_mode: str, root: Path = PROJECT_ROOT
) -> Path:
    return root / "prompts" / "variants" / variant / f"{reasoning_mode}.md"


def expected_prompts() -> dict[Path, str]:
    return {
        prompt_path_for(variant, reasoning_mode): build_prompt(variant, reasoning_mode)
        for variant in VARIANTS
        for reasoning_mode in REASONING_MODES
    }


def write_prompts() -> None:
    expected = expected_prompts()
    PROMPT_ROOT.mkdir(parents=True, exist_ok=True)
    for path, content in expected.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for path in PROMPT_ROOT.glob("*/*.md"):
        if path not in expected:
            path.unlink()


def check_prompts() -> list[Path]:
    stale: list[Path] = []
    for path, expected in expected_prompts().items():
        if not path.exists() or path.read_text(encoding="utf-8") != expected:
            stale.append(path)
    return stale


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--write", action="store_true", help="Write generated prompt files."
    )
    action.add_argument(
        "--check", action="store_true", help="Check generated prompt files."
    )
    args = parser.parse_args()

    if args.write:
        write_prompts()
        print(f"Wrote {len(expected_prompts())} prompt files under {PROMPT_ROOT}")
        return 0

    stale = check_prompts()
    if stale:
        for path in stale:
            print(f"Stale or missing prompt: {path}", file=sys.stderr)
        return 1
    print("Prompt files are up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
