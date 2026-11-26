"""Structural checks only. Never solve, simplify, or judge the student's mathematics."""
import re


def blocks(reading):
    for item in reading["items"]:
        yield from item["printed_blocks"]
        yield from item["student_blocks"]


def local_errors(reading):
    ids = set()
    for b in blocks(reading):
        key = b["block_id"]
        if b["page"] != 1 or not re.fullmatch(r"p1-b[1-9]\d*", key) or key in ids:
            return ["page-local block identity mismatch"]
        ids.add(key)
    return []


def broken_math(text):
    pieces = re.split(r"(?<!\\)\$", text)
    if len(pieces) % 2 == 0:
        return True
    for expr in pieces[1::2]:
        depth = 0
        for char in re.findall(r"(?<!\\)[{}]", expr):
            depth += 1 if char == "{" else -1
            if depth < 0:
                return True
        if depth:
            return True
        delimiters = re.findall(r"\\(left|right)(?![A-Za-z])", expr)
        if delimiters.count("left") != delimiters.count("right") or re.search(r"\\(?:d?frac|sqrt|int_|sum_)\s*$", expr):
            return True
        stack = []
        for tag, name in re.findall(r"\\(begin|end)\{([^}]+)\}", expr):
            if tag == "begin":
                stack.append(name)
            elif not stack or stack.pop() != name:
                return True
        if stack:
            return True
    return False


def inspect_reading(reading, prep):
    reasons, flagged = set(), set()
    if not any(b["content"].strip() for b in blocks(reading)):
        if prep.get("has_ink", True) or "BLANK" not in reading["quality_flags"]:
            reasons.add("EMPTY_READING")
    for b in blocks(reading):
        text = b["content"]
        reason = ("EMPTY_BLOCK" if not text.strip() else "UNREADABLE" if "판독 불가" in text
                  else "UNCERTAIN" if b.get("low_confidence") else "LATEX_STRUCTURE" if broken_math(text) else None)
        if reason:
            reasons.add(reason)
            flagged.add(b["block_id"])
    return sorted(reasons), flagged


def signature(reading):
    # Do not use algebraic equivalence, drop signs, or compare model confidence scores.
    return [(it.get("item_label"), it.get("in_frame", "FULL"),
             [(b["content"], b.get("role", "ATTEMPT")) for b in it["printed_blocks"]],
             [(b["content"], b.get("role", "ATTEMPT")) for b in it["student_blocks"]])
            for it in reading["items"]]
