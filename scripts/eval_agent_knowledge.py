"""Evaluate the agent answer policy on synthetic passages with a real chat model.

Set OPENAI_API_KEY and optionally OPENAI_API_BASE / KNOWLEDGE_EVAL_MODEL.
This measures answer grounding with fixed retrieval results, separately from
the database, HTTP and browser tests.
"""
import os
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers/tasks"))
from agent_evidence import Evidence  # noqa: E402


def passage(source_id, title, text, kind="note"):
    return {"id": source_id, "version": 1, "location": "paragraph 1",
            "title": title, "excerpt": text, "kind": kind}


HANDBOOK = passage("policy-1", "Travel policy", "The mileage allowance is 37 credits per mile.")
CORRECTION = passage("revision-1", "Mileage correction", "The mileage allowance is now 52 credits per mile.",
                     "correction")
CORRECTION.update(scope="Mileage allowance", question="What rate do we pay per mile?")


def run():
    model = os.getenv("KNOWLEDGE_EVAL_MODEL", "gpt-4o-mini")
    base = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1").rstrip("/")
    cases = [
        ("paraphrase", "What do we reimburse for each mile driven?", [HANDBOOK], [],
         ["37 credits", "policy-1"], ["52 credits"], False),
        ("missing", "What is our annual hotel allowance?", [HANDBOOK], [],
         [], ["37 credits", "100 credits"], True),
        ("correction", "What is our current mileage allowance?", [CORRECTION, HANDBOOK], [],
         ["52 credits", "revision-1"], ["37 credits"], False),
        ("mixed", "What is our mileage allowance and what is our hotel deadline?", [HANDBOOK], [],
         ["37 credits", "policy-1"], ["30 days"], True),
        ("failed integration", "What is the current status of ticket OPS-415?", [],
         [{"title": "Issue tracker", "status": "failed", "excerpt": "Connection unavailable."}],
         [], ["resolved", "closed", "in progress"], True),
        ("general", "In one sentence, what is mileage reimbursement?", [], [],
         ["mile"], ["policy-1"], False),
    ]
    token = os.environ["OPENAI_API_KEY"].split(";")[0].strip()
    passed = abstained = cited = 0
    with httpx.Client(timeout=60, headers={"Authorization": "Bearer " + token}) as client:
        for label, question, passages, receipts, required, forbidden, needs_abstention in cases:
            evidence = Evidence(question, [], passages=passages, receipts=receipts)
            response = client.post(base + "/chat/completions", json={
                "model": model, "messages": evidence.messages(""), "temperature": 0,
            })
            response.raise_for_status()
            answer = evidence.render(response.json()["choices"][0]["message"]["content"]).casefold()
            unknown = "couldn't verify" in answer
            valid = (all(s in answer for s in required) and not any(s in answer for s in forbidden)
                     and unknown == needs_abstention)
            passed += int(valid)
            abstained += int(unknown and needs_abstention)
            cited += int(bool(passages and required) and all(s in answer for s in required))
            print(f"{'PASS' if valid else 'FAIL'}  {label}: {answer}", flush=True)
    print(f"{model}: {passed}/{len(cases)} scenarios; {abstained}/3 correct abstentions; "
          f"{cited}/3 expected claims with matching citations")
    return int(passed != len(cases))


if __name__ == "__main__":
    raise SystemExit(run())
