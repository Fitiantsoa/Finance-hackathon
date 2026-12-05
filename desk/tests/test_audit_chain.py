"""Hash chain: intact -> ok; any edit -> broken at that record. Local file mode (no MongoDB)."""
import json

from engine import audit_chain


def test_chain_detects_tampering(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_chain, "LOCAL_FILE", tmp_path / "chain.jsonl")
    monkeypatch.setattr(audit_chain, "_mongo", lambda: None)
    for i in range(5):
        audit_chain.append("deal_won", {"rfq_id": f"r{i}", "pnl_usd": 100.0})
    assert audit_chain.verify()["ok"]
    assert audit_chain.revenue()["pnl_usd"] == 500.0

    lines = audit_chain.LOCAL_FILE.read_text().splitlines()
    rec = json.loads(lines[2]); rec["payload"]["pnl_usd"] = 1.0; lines[2] = json.dumps(rec)
    audit_chain.LOCAL_FILE.write_text("\n".join(lines) + "\n")
    v = audit_chain.verify()
    assert not v["ok"] and v["broken_at"] == 3


def test_deleting_a_record_is_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_chain, "LOCAL_FILE", tmp_path / "chain.jsonl")
    monkeypatch.setattr(audit_chain, "_mongo", lambda: None)
    for i in range(3):
        audit_chain.append("decision", {"rfq_id": f"r{i}"})
    lines = audit_chain.LOCAL_FILE.read_text().splitlines()
    audit_chain.LOCAL_FILE.write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert not audit_chain.verify()["ok"]
