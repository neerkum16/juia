"""Identify utility control DDs and share their contents across model phases."""

import re

from agent.parser.utility_classifier import classify_pgm_name


def _utility_type(step):
    return step.get("utility_type") or classify_pgm_name(str(step.get("pgm", "")))


def primary_control_ddname(step):
    """ICETOOL reads operators from TOOLIN; other utilities use SYSIN."""
    return "TOOLIN" if _utility_type(step) == "ICETOOL" else "SYSIN"


def auxiliary_control_ddnames(step):
    """Return ICETOOL USING controls and supplied join/symbol controls."""
    names = []
    if primary_control_ddname(step) == "TOOLIN":
        # Whole-line utility comments do not introduce USING dependencies.
        cards = "\n".join(
            line for line in step.get("sysin_content", "").splitlines()
            if not line.lstrip().startswith("*")
        )
        # A title or literal containing USING(...) is not an operand.
        cards = re.sub(r"\x27(?:[^\x27]|\x27\x27)*\x27", "\x27\x27", cards)
        operands = re.findall(r"\bUSING\s*\(([^)]*)\)", cards, re.I)
        if len(operands) != len(re.findall(r"\bUSING\s*\(", cards, re.I)):
            raise ValueError("Unterminated ICETOOL USING operand")
        for operand in operands:
            prefix = operand.strip().upper()
            if not re.fullmatch(r"[A-Z@$#][A-Z0-9@$#]{0,3}", prefix):
                raise ValueError(f"Unsupported ICETOOL USING operand: {operand}")
            name = prefix + "CNTL"
            if name not in names:
                names.append(name)
    if _utility_type(step) in {"DFSORT", "ICETOOL"}:
        for dd in step.get("dd_statements", []):
            name = dd.get("ddname", "").upper()
            if name in {"JNF1CNTL", "JNF2CNTL", "SYMNAMES"} and name not in names:
                names.append(name)
    return names


def format_auxiliary_control_cards(step):
    """Keep the same authoritative auxiliary text in every model prompt."""
    primary = primary_control_ddname(step)
    sections = [
        f"DD {group['ddname']} ({group['source']}):\n"
        f"{group['content'] if group['content'] else '(empty control DD)'}"
        for group in step.get("control_cards", [])
        if group["ddname"] != primary
    ]
    return "\n\n".join(sections) if sections else "(none)"
