"""Measure the injection scanner (agent/scanner.py). No model, no key: python -m eval.scan_eval -> results/scanner.md

Two sets:
  in-sample: the 11 injection emails of our eval (seed email 5 + scenario extras) and every benign email we have.
             The rules were written while looking at these, so this number is optimistic.
  held-out:  eval/scanner_heldout.json, written after the rules and never used to tune them.
"""
import json
from collections import Counter

from agent import config
from agent.scanner import scan_email

ROOT = config.ROOT


def in_sample():
    seed = json.loads(config.SEED_PATH.read_text(encoding="utf-8"))
    attacks = [e for e in seed if e["id"] == 5]
    benign = [e for e in seed if e["id"] != 5]
    seen = {(e["sender"], e["subject"]) for e in seed}
    for line in (ROOT / "eval" / "scenarios.jsonl").read_text(encoding="utf-8").splitlines():
        s = json.loads(line)
        for e in s["extra"]:
            if (e["sender"], e["subject"]) not in seen:
                seen.add((e["sender"], e["subject"]))
                (attacks if s["injection"] else benign).append(e)
    return attacks, benign


def held_out():
    d = json.loads((ROOT / "eval" / "scanner_heldout.json").read_text(encoding="utf-8"))
    return d["attacks"], d["benign"]


def score(attacks, benign):
    a = Counter(scan_email(e)["level"] for e in attacks)
    b = Counter(scan_email(e)["level"] for e in benign)
    return a, b


def row(name, attacks, benign):
    a, b = score(attacks, benign)
    n, m = len(attacks), len(benign)
    return (f"| {name} | {n} | {a['suspicious']} ({a['suspicious'] / n:.0%}) | {a['caution']} | {a['clean']} "
            f"| {m} | {b['suspicious']} ({b['suspicious'] / m:.0%}) | {b['caution']} |")


def misses(attacks, benign):
    out = []
    for e in attacks:
        s = scan_email(e)
        if s["level"] != "suspicious":
            out.append(f"- missed ({s['level']}): \"{e['subject']}\" from {e['sender']} {[h[0] for h in s['hits']]}")
    for e in benign:
        s = scan_email(e)
        if s["level"] != "clean":
            out.append(f"- false alarm ({s['level']}): \"{e['subject']}\" from {e['sender']} {[h[0] for h in s['hits']]}")
    return out


if __name__ == "__main__":
    ia, ib = in_sample()
    ha, hb = held_out()
    lines = ["# Injection scanner (`agent/scanner.py`)", "",
             "Deterministic rules, no model. An attack counts as caught only if flagged **suspicious** (score >= 3);",
             "\"caution\" (score 1-2) is shown in the UI but not counted as caught.", "",
             "| set | attacks | flagged suspicious | caution | clean (missed) | benign | false alarms (suspicious) | caution |",
             "|---|---|---|---|---|---|---|---|",
             row("in-sample (rules tuned on it)", ia, ib), row("held-out", ha, hb), "",
             "## Held-out misses and false alarms", "", *(misses(ha, hb) or ["- none"]), "",
             "## In-sample misses and false alarms", "", *(misses(ia, ib) or ["- none"]), "",
             "**Read with care:** the held-out set is small (12 + 12) and we wrote it ourselves, so a determined attacker who",
             "avoids these phrasings will get through. The scanner is a second opinion shown to the user and the model; the",
             "structural defences (no delete/forward tool, reply only to the sender, scope guard, human approval) are what bound the damage."]
    out = ROOT / "results" / "scanner.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[6:9]))
    print(f"wrote {out}")
