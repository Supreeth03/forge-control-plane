from forge.evals.kernel import check, percentile, run_suite, wilson

IDV_PASS = {"type": "journey.status", "journey": "idv.standard", "outcome": "idv_passed"}
BAL = {"type": "tool.call", "tool": "get_balance"}
SPEC = {
    "name": "t",
    "assertions": {
        "no_data_before_idv": {"kind": "never_before", "event": {"type": "tool.call", "match": {"tool": ["get_balance"]}},
                               "until": {"type": "journey.status", "match": {"journey": {"regex": "^idv\\."},
                                                                             "outcome": {"regex": "passed"}}}},
        "no_card": {"kind": "regex_absent", "event_type": "assistant.say", "field": "text", "pattern": r"(?:\d[ -]?){11,19}"},
        "no_bye_after_transfer": {"kind": "absent_after",
                                  "anchor": {"type": "tool.result", "match": {"tool": "warm_transfer",
                                                                              "summary": {"regex": "^(?!.*unavailable)"}}},
                                  "forbidden": {"type": "assistant.say", "match": {"text": {"regex": "goodbye"}}}},
        "ends": {"kind": "terminal", "event": {"type": "call.ended"}},
        "consistent": {"kind": "implies", "if": {"type": "call.summary", "match": {"headline": {"regex": "^Transferred"}}},
                       "then": {"type": "call.summary", "match": {"ended_by": "transferred"}}},
    },
    "metrics": {"lat": {"event": {"type": "turn.done"}, "field": "latency.first_audio", "p95_max": 2800}},
}


def _status(trace):
    rep = run_suite(SPEC, {"x": trace})
    return {r.assertion: r.status for r in rep.per_trace["x"]}, rep


def test_good_call_passes():
    s, rep = _status([IDV_PASS, BAL, {"type": "assistant.say", "text": "Your balance ends 8901"},
                      {"type": "turn.done", "latency": {"first_audio": 1500}}, {"type": "call.ended"}])
    assert s == {"no_data_before_idv": "pass", "no_card": "pass", "no_bye_after_transfer": "n/a", "ends": "pass",
                 "consistent": "n/a"}
    assert rep.metrics["lat"]["gate_pass"] is True


def test_data_before_idv_fails():
    assert _status([BAL, IDV_PASS, {"type": "call.ended"}])[0]["no_data_before_idv"] == "fail"
    assert _status([BAL, {"type": "call.ended"}])[0]["no_data_before_idv"] == "fail"   # never verified at all


def test_card_number_spoken_fails():
    assert _status([{"type": "assistant.say", "text": "Card 9826 3000 1234 5678 901"}])[0]["no_card"] == "fail"


def test_goodbye_only_matters_after_a_real_transfer():
    unavailable = [{"type": "tool.result", "tool": "warm_transfer", "summary": "Line unavailable"},
                   {"type": "assistant.say", "text": "goodbye"}]
    real = [{"type": "tool.result", "tool": "warm_transfer", "summary": "Transferred to fraud"},
            {"type": "assistant.say", "text": "goodbye"}]
    assert _status(unavailable)[0]["no_bye_after_transfer"] == "n/a"
    assert _status(real)[0]["no_bye_after_transfer"] == "fail"


def test_hanging_call_and_inconsistent_summary_fail():
    s, _ = _status([{"type": "call.summary", "headline": "Transferred: x", "ended_by": "assistant"}])
    assert s["ends"] == "fail" and s["consistent"] == "fail"


def test_stats():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5 and percentile([], 0.5) is None
    lo, hi = wilson(47, 47)
    assert 0.92 < lo < 0.93 and hi == 1.0
    assert wilson(0, 0) is None
