"""Memory Market against a real Provenance Ledger, for two gaps the Agent Memory Atlas re-read of
25d6b1a named (2026-11-25):

* reconcile_provenance linked a ``created`` receipt by content hash alone, so a receipt anyone
  appended for an unattested public unit became that unit's own. It now takes only the owner's.
* The market keeps each unit's receipt id and chain root, and nothing compared them with the
  ledger, whose own chain_head check compares the ledger database with itself.
  ``reconcile_provenance --check`` does that comparison.
"""
from io import StringIO
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from memory_market.clients import receipt_parents, receipt_refs
from memory_market.models import MemoryCreate
from memory_market.reconcile_provenance import check, main, read_heads, reconcile
from memory_market.store import MemoryStore
from provenance_ledger.crypto import Signer
from provenance_ledger.models import AttestationCreate
from provenance_ledger.store import Ledger


class LedgerClients:
    """TrustClients' ledger calls, answered by a Ledger object instead of HTTP."""

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def lineage(self, memory_id):
        return self.ledger.lineage(memory_id).model_dump(mode="json")

    def verify_receipt(self, receipt_id):
        try:
            return self.ledger.verify(receipt_id, full_chain=True).model_dump(mode="json")
        except KeyError:
            return {"receipt_id": receipt_id, "valid": False, "checks": {"exists": False}}

    def created_receipt(self, unit):
        from memory_market.clients import TrustClients

        probe = TrustClients.__new__(TrustClients)
        probe.lineage = self.lineage
        return TrustClients.created_receipt(probe, unit)

    def attest(self, unit, event_type, actor_id, metadata=None):
        return self.ledger.append(AttestationCreate(
            memory_id=unit.id, event_type=event_type, content_hash=unit.content_hash, actor_id=actor_id,
            source_refs=receipt_refs(unit), parent_memory_ids=receipt_parents(unit), metadata=metadata or {},
        )).model_dump(mode="json")


@pytest.fixture()
def pair(tmp_path, monkeypatch):
    monkeypatch.delenv("ATTESTED_PQC_ENABLED", raising=False)
    store = MemoryStore(str(tmp_path / "market.sqlite3"))
    ledger = Ledger(str(tmp_path / "ledger.sqlite3"), Signer(str(tmp_path / "ledger.pem")))
    return store, ledger, LedgerClients(ledger)


def test_reconcile_does_not_link_a_created_receipt_someone_else_appended(approved_memory, pair):
    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="public", content="body", visibility="public"), "agent:owner")
    # A receipt for this unit's id and content in another actor's name (any operator-route caller;
    # through the hub the ledger now refuses it outright).
    planted = ledger.append(AttestationCreate(memory_id=unit.id, event_type="created",
                                              content_hash=unit.content_hash, actor_id="aimarket:bref-" + "e" * 32))
    assert reconcile(store, clients) == {"unattested": 1, "linked": 0, "attested": 1, "failed": 0}
    linked = store.get_unchecked(unit.id).provenance.receipt_id
    assert linked != planted.id
    assert ledger.get(linked).actor_id == "agent:owner"


def test_check_finds_a_chain_truncated_with_its_head_moved(approved_memory, pair):
    store, ledger, clients = pair
    kept = approved_memory(store, MemoryCreate(title="kept", content="one"), "agent:owner")
    cut = approved_memory(store, MemoryCreate(title="cut", content="two"), "agent:owner")
    assert reconcile(store, clients)["attested"] == 2
    second = clients.attest(cut, "verified", "truth-layer", {"status": "supported"})
    store.set_provenance(cut.id, second["id"], second["chain_root"], created=False)
    assert check(store, clients) == {"attested": 2, "matching": 2, "unreachable": 0, "mismatched": []}

    # Someone with write access to the ledger database deletes the newest receipt and moves the head
    # back. The ledger's own checks pass; the root the market kept does not match.
    first = ledger.lineage(cut.id).receipts[0]
    with ledger.connection:
        ledger.connection.execute("DELETE FROM receipts WHERE id = ?", (second["id"],))
        ledger.connection.execute("UPDATE receipt_heads SET chain_root = ? WHERE memory_id = ?",
                                  (first.chain_root, cut.id))
    assert ledger.verify(first.id).valid is True

    outcome = check(store, clients)
    assert outcome["matching"] == 1 and outcome["unreachable"] == 0
    assert outcome["mismatched"] == [{"memory_id": cut.id, "receipt_id": second["id"],
                                      "problem": "the recorded receipt is no longer in the ledger chain"}]


def test_check_finds_a_rewritten_receipt(approved_memory, pair):
    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="kept", content="one"), "agent:owner")
    reconcile(store, clients)
    receipt_id = store.get_unchecked(unit.id).provenance.receipt_id
    with ledger.connection:
        ledger.connection.execute("UPDATE receipts SET actor_id = 'someone' WHERE id = ?", (receipt_id,))
    problem = check(store, clients)["mismatched"][0]["problem"]
    assert problem.startswith("the ledger does not verify the receipt: ") and "event_hash" in problem


def test_check_validates_each_receipt_beyond_the_recorded_market_receipt(approved_memory, pair, monkeypatch):
    from fastapi.testclient import TestClient
    import provenance_ledger.app as ledger_app

    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="kept", content="one"), "agent:owner")
    reconcile(store, clients)
    anchor = store.get_unchecked(unit.id).provenance.receipt_id
    later = clients.attest(unit, "verified", "truth-layer")
    assert check(store, clients)["matching"] == 1
    monkeypatch.setattr(ledger_app, "ledger", lambda: ledger)
    token = "synthetic-internal-capability-token"
    monkeypatch.setenv("AIMARKET_CAPABILITY_TOKEN", token)
    client = TestClient(ledger_app.app)

    def verify_in_hub(**options):
        response = client.post(
            "/capabilities/receipt-verify/receipt.verify@v1/invoke",
            json={"input": {"receipt_id": anchor, **options}},
            headers={"X-AIMarket-Internal-Token": token},
        )
        assert response.status_code == 200
        return response.json()["result"]

    assert verify_in_hub(full_chain=True)["checks"]["full_lineage"] is True

    with ledger.connection:
        ledger.connection.execute("UPDATE receipts SET actor_id = ? WHERE id = ?", ("wrong-actor", later["id"]))
    assert verify_in_hub()["valid"] is True
    assert verify_in_hub(full_chain=True)["checks"]["full_lineage"] is False
    assert check(store, clients)["mismatched"][0]["problem"] == "the ledger does not verify the receipt: full_lineage"


def test_retained_head_guards_a_later_suffix(approved_memory, pair, monkeypatch, tmp_path, capsys):
    import memory_market.app as market_app
    import memory_market.reconcile_provenance as provenance

    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="kept", content="one"), "agent:owner")
    reconcile(store, clients)
    first = ledger.lineage(unit.id).receipts[0]
    later = clients.attest(unit, "verified", "truth-layer")
    monkeypatch.setattr(market_app, "store", lambda: store)
    monkeypatch.setattr(provenance, "TrustClients", lambda _: clients)
    assert main(["--export-heads"]) == 0
    checkpoint = tmp_path / "retained-heads.json"
    checkpoint.write_text(capsys.readouterr().out)
    assert read_heads(checkpoint)[unit.id] == {"receipt_id": later["id"], "chain_root": later["chain_root"]}
    assert main(["--check", "--against", str(checkpoint)]) == 0
    capsys.readouterr()
    successor = clients.attest(unit, "verified", "truth-layer")
    monkeypatch.setattr(provenance.sys, "stdin", StringIO(checkpoint.read_text()))
    assert main(["--export-heads", "--against", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["heads"][unit.id]["receipt_id"] == successor["id"]

    with ledger.connection:
        ledger.connection.execute("DELETE FROM receipts WHERE id IN (?, ?)", (later["id"], successor["id"]))
        ledger.connection.execute("UPDATE receipt_heads SET chain_root = ? WHERE memory_id = ?",
                                  (first.chain_root, unit.id))
    assert check(store, clients)["matching"] == 1
    assert main(["--check", "--against", str(checkpoint)]) == 2
    assert "independently retained head is no longer in the ledger chain" in capsys.readouterr().out
    monkeypatch.setattr(provenance.sys, "stdin", StringIO(checkpoint.read_text()))
    assert main(["--export-heads", "--against", "-"]) == 2
    output = capsys.readouterr()
    assert output.out == "" and "independently retained head" in output.err


def test_host_checkpoint_is_advanced_only_after_verified_export(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "scripts" / "provenance-checkpoint.py"
    helper = runpy.run_path(str(path))
    checkpoint = tmp_path / "heads.json"
    values = {"code": 0, "body": b'{"format":"attested-memory-heads-v1","heads":{}}'}
    calls = []

    def run(command, *, input, stdout, check):
        calls.append((command[-3:], input))
        stdout.write(values["body"])
        return SimpleNamespace(returncode=values["code"])

    monkeypatch.setattr(helper["subprocess"], "run", run)
    with pytest.raises(FileNotFoundError):
        helper["update"](tmp_path, initialize=False)
    assert calls == []
    assert helper["update"](tmp_path, initialize=True) == 0
    baseline = checkpoint.read_bytes()
    assert calls[-1][0][-1] == "--export-heads" and calls[-1][1] == b""
    for status in (1, 2):
        values["code"] = status
        values["body"] = b"partial output"
        assert helper["update"](tmp_path, initialize=False) == status
        assert calls[-1] == (["--export-heads", "--against", "-"], baseline)
        assert checkpoint.read_bytes() == baseline
    values["code"] = 0
    with pytest.raises(ValueError):
        helper["update"](tmp_path, initialize=True)
    assert calls[-1][1] == baseline and checkpoint.read_bytes() == baseline
    values["body"] = json.dumps({"format": "attested-memory-heads-v1", "heads": {
        "mem_" + "0" * 24: {"receipt_id": "receipt", "chain_root": "sha256:" + "0" * 64},
    }}).encode()
    assert helper["update"](tmp_path, initialize=False) == 0
    assert checkpoint.read_bytes() == values["body"]
    values["body"] = baseline
    with pytest.raises(ValueError, match="omitted a retained memory"):
        helper["update"](tmp_path, initialize=False)
    assert checkpoint.read_bytes() != baseline
    assert checkpoint.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".heads-*"))


def test_a_payment_receipt_before_the_creation_receipt_leaves_the_unit_for_reconcile(approved_memory, pair):
    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="paid", content="body", visibility="paid", price_usdc="1.00"),
                        "agent:owner")
    shared = clients.attest(unit, "shared", "memory-market:payment", {"settlement": "sha256:" + "0" * 64})
    store.set_provenance(unit.id, shared["id"], shared["chain_root"], created=False)
    assert reconcile(store, clients) == {"unattested": 1, "linked": 0, "attested": 1, "failed": 0}
    assert [r.event_type for r in ledger.lineage(unit.id).receipts] == ["shared", "created"]
    assert check(store, clients)["matching"] == 1


@pytest.mark.parametrize("change", ["text", "text_and_hash", "owner"])
def test_checkpoint_requires_the_signed_creation_to_match_the_stored_unit(approved_memory, pair, change):
    from memory_market.store import content_hash

    store, _, clients = pair
    unit = approved_memory(store, MemoryCreate(title="test", content="one"), "agent:owner")
    reconcile(store, clients)
    later = clients.attest(unit, "verified", "truth-layer")
    store.set_provenance(unit.id, later["id"], later["chain_root"], created=False)
    assert check(store, clients)["matching"] == 1
    with store.connection:
        if change == "owner":
            store.connection.execute("UPDATE memories SET owner_id=? WHERE id=?", ("agent:other", unit.id))
        else:
            digest = content_hash("two") if change == "text_and_hash" else unit.content_hash
            store.connection.execute("UPDATE memories SET content=?, content_hash=? WHERE id=?", ("two", digest, unit.id))
    export = {}
    result = check(store, clients, observed_heads=export)
    assert result["matching"] == 0 and result["mismatched"][0]["memory_id"] == unit.id
    assert export == {}


def test_missing_middle_receipt_prevents_export(approved_memory, pair):
    store, ledger, clients = pair
    unit = approved_memory(store, MemoryCreate(title="test", content="one"), "agent:owner")
    reconcile(store, clients)
    middle = clients.attest(unit, "verified", "truth-layer")
    clients.attest(unit, "verified", "truth-layer")
    with ledger.connection:
        ledger.connection.execute("DELETE FROM receipts WHERE id=?", (middle["id"],))
    export = {}
    assert check(store, clients, observed_heads=export)["mismatched"]
    assert export == {}


def test_offline_client_checks_real_hybrid_receipts_and_prior_head(approved_memory, tmp_path, monkeypatch):
    from copy import deepcopy
    from attested_memory import IntegrityError, content_hash, verify_lineage

    monkeypatch.setenv("ATTESTED_PQC_ENABLED", "1")
    monkeypatch.setenv("ATTESTED_PQC_REQUIRE", "1")
    signer = Signer(str(tmp_path / "hybrid.pem"))
    ledger = Ledger(str(tmp_path / "ledger.sqlite3"), signer)
    clients = LedgerClients(ledger)
    store = MemoryStore(str(tmp_path / "market.sqlite3"))
    unit = approved_memory(store, MemoryCreate(title="test", content="Привет 🌍"), "agent:owner")
    reconcile(store, clients)
    record = store.get_unchecked(unit.id).model_dump(mode="json")
    keys = {signer.public_key: signer.pq_public_key}
    first = clients.lineage(unit.id)
    previous = verify_lineage(record, first, memory_id=unit.id, trusted_keys=keys)
    later = clients.attest(unit, "verified", "truth-layer", {"label": "привет"})
    complete = clients.lineage(unit.id)
    head = verify_lineage(record, complete, memory_id=unit.id, trusted_keys=keys, retained_root=previous)
    assert head == later["chain_root"]
    with pytest.raises(IntegrityError, match="retained"):
        verify_lineage(record, first, memory_id=unit.id, trusted_keys=keys, retained_root=head)
    with pytest.raises(IntegrityError, match="untrusted"):
        verify_lineage(record, complete, memory_id=unit.id, trusted_keys={})
    with pytest.raises(IntegrityError, match="unexpected memory"):
        verify_lineage(record, complete, memory_id="other", trusted_keys=keys)
    for change in ({"content": "other", "content_hash": content_hash("other")}, {"owner_id": "other"},
                   {"provenance": {**record["provenance"], "lineage_root": head}}):
        with pytest.raises(IntegrityError):
            verify_lineage({**record, **change}, complete, memory_id=unit.id, trusted_keys=keys)
    for field in ("signature", "pq_signature", "pq_algorithm", "pq_public_key",
                  "metadata", "previous_root", "event_hash", "memory_id"):
        altered = deepcopy(complete)
        row = altered["receipts"][-1]
        if field in ("signature", "pq_signature"):
            row[field] = ("B" if row[field][0] == "A" else "A") + row[field][1:]
        else:
            row[field] = None
        with pytest.raises(IntegrityError):
            verify_lineage(record, altered, memory_id=unit.id, trusted_keys=keys)

    with ledger.connection:
        ledger.connection.execute("UPDATE receipts SET pq_algorithm=NULL WHERE id=?", (later["id"],))
    assert not ledger.verify(later["id"], full_chain=True).valid
