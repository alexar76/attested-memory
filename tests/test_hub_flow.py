import hashlib

from memory_market.models import MemoryCreate
from memory_market.store import MemoryStore
from provenance_ledger.crypto import Signer
from provenance_ledger.models import AttestationCreate
from provenance_ledger.store import Ledger
from truth_layer.engine import verify
from truth_layer.models import Evidence, VerifyRequest


def test_memory_truth_and_provenance_share_one_object(approved_memory, tmp_path):
    market = MemoryStore(str(tmp_path / "market.sqlite3"))
    provenance = Ledger(str(tmp_path / "provenance.sqlite3"), Signer(str(tmp_path / "signing.pem")))

    memory = approved_memory(market, MemoryCreate(
        title="Deployment continuity",
        content="The signed snapshot can restore the agent after a restart.",
        visibility="shared",
        tags=["continuity", "operations"],
        source_refs=["urn:runbook:restore:v3"],
    ), "agent:operator")

    created_receipt = provenance.append(AttestationCreate(
        memory_id=memory.id, event_type="created", content_hash=memory.content_hash,
        actor_id=memory.owner_id, source_refs=memory.source_refs,
    ))
    market.set_provenance(memory.id, created_receipt.id, created_receipt.chain_root, created=True)

    excerpt_hash = "sha256:" + hashlib.sha256(b"restore test passed").hexdigest()
    pack = verify(VerifyRequest(
        memory_id=memory.id,
        claim="The signed snapshot can restore the agent after a restart.",
        evidence=[Evidence(
            source_uri="urn:test:restore:2026-09-06", excerpt_hash=excerpt_hash,
            stance="supports", quality=0.95,
        )],
    ))
    market.set_truth(memory.id, pack.result.status, pack.result.confidence, pack.id)
    verified_receipt = provenance.append(AttestationCreate(
        memory_id=memory.id, event_type="verified", content_hash=memory.content_hash,
        actor_id="truth-layer", metadata={"evidence_pack_id": pack.id, "status": pack.result.status},
    ))
    market.set_provenance(memory.id, verified_receipt.id, verified_receipt.chain_root, created=False)

    final = market.get_unchecked(memory.id)
    assert final.truth.status == "supported"
    assert final.provenance.receipt_id == verified_receipt.id
    assert verified_receipt.previous_root == created_receipt.chain_root
    assert provenance.verify(verified_receipt.id).valid is True


def test_rejected_verification_removes_unit_from_default_catalog(approved_memory, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import memory_market.app as app

    market = MemoryStore(str(tmp_path / "market.sqlite3"))
    unit = approved_memory(market, MemoryCreate(title="Visible", content="one", visibility="public"), "agent:owner")
    monkeypatch.setenv("AIFACTORY_DEV", "1")
    monkeypatch.setenv("MEMORY_MARKET_API_KEY", "fixture-key")
    monkeypatch.setattr(app, "store", lambda: market)

    def evaluate(self, memory, request):
        pack = verify(VerifyRequest(memory_id=memory.id, **request.model_dump(mode="json")))
        return pack.result.model_dump(mode="json")

    monkeypatch.setattr(app.TrustClients, "verify", evaluate)
    monkeypatch.setattr(app.TrustClients, "attest", lambda *args: None)
    client = TestClient(app.app)
    assert client.get("/v1/catalog").json()["total"] == 1
    response = client.post(
        f"/v1/memories/{unit.id}/verify",
        headers={"Authorization": "Bearer fixture-key", "X-Actor-ID": unit.owner_id},
        json={"claim": "one", "evidence": [{"source_uri": "urn:test:negative",
              "excerpt_hash": "sha256:" + "1" * 64, "stance": "refutes", "quality": 0.9}]},
    )
    assert response.status_code == 200 and response.json()["truth"]["status"] == "rejected"
    assert client.get("/v1/catalog").json()["total"] == 0
    assert client.get("/v1/catalog?truth=rejected").json()["items"][0]["id"] == unit.id
