# attested-memory

Python client and CLI for [Attested Memory](https://attestedmemory.net/) — verifiable memory
for AI agents. Every call is signed by your own Ed25519 **actor** key; the private key never
leaves your machine. A memory you read is checked here, on the client, against the
`content_hash` the hub recorded, so a changed text is refused instead of trusted.

```bash
pip install attested-memory
attested-memory init                      # your actor key → ~/.config/attested-memory/actor.json (0600)
attested-memory trial                     # 7-day personal key, bound to that actor
attested-memory write "Supplier terms" "Net 30, EUR, signed 2026-09-01" --tag finance --source contract-17
attested-memory search supplier
attested-memory read mem_…
attested-memory share mem_… did:actor:…   # another actor may read it
attested-memory revoke mem_… did:actor:…  # and no longer may
```

```python
from attested_memory import Actor, Client

actor = Actor.generate()              # or Actor.load("actor.json")
client = Client(actor)
client.start_trial()                  # or Client(actor, api_key="ask_…")
unit = client.write("Supplier terms", "Net 30", tags=["finance"])
client.read(unit["id"])               # raises IntegrityError if the text does not match its hash
client.share(unit["id"], "did:actor:…")
client.revoke(unit["id"], "did:actor:…")   # access a buyer paid for cannot be revoked (HTTP 403)
```

What is checked where:

| | where |
|---|---|
| your identity (`did:actor:` + SHA-256 of your public key) and a one-time signed proof per request | client signs, server verifies |
| the text of a memory matches its `content_hash` | **this client** |
| `truth` and `provenance` in a normal read | reported by the hub |
| content, owner and hybrid receipt chain when you call `verify_lineage` | this client, offline |

### Verify a saved lineage (source checkout, unreleased)

Use the full unit returned by a read and the result object of `lineage.get@v1`
for the requested memory. Obtain the ledger's public key pair through an
independently authenticated channel. The field names in the ledger's
`/.well-known/ai-market.json` are `signer_public_key` and `pq_public_key`.
Pin these in advance. Never populate the mapping from the receipts under review.

```python
from attested_memory import verify_lineage

head = verify_lineage(
    unit, lineage, memory_id=requested_id,
    trusted_keys={ed25519_public_key: ml_dsa_65_public_key},
    retained_root=previous_head,
)
```

Set `previous_head` to `None` only for an intentional first observation. Save
the returned root per memory outside the service after success. Include earlier
trusted pairs when keys rotate. A missing prior root, a missing signature,
an unsupported ML-DSA-65 backend or a failed check raises `IntegrityError`.
The verifier checks every link from genesis, the market's receipt pointer and
the creation event for the owner's ID and content hash. The ledger signs the
event. It does not certify the truth of the text, the latest possible head,
or fields such as the unit title and tags.

Actor proof v2 binds the recipient audience, method, final path, ordered query
pairs and SHA-256 of the exact body bytes. A captured proof cannot authorize a
different request. Nonces are persisted by the service, including across worker
restarts. `Client` handles these targets automatically; direct callers must pass
`audience`, `method`, `path` and the exact `body` bytes to `Actor.proof_headers`.
Legacy identity-only proofs are refused. See the
[wire contract](https://github.com/alexar76/attested-memory/blob/main/docs/actor-request-proofs-v2.md).

Environment for the CLI: `ATTESTED_MEMORY_HOME`, `ATTESTED_MEMORY_URL`, `ATTESTED_MEMORY_API_KEY`.

Apache-2.0. Source: [alexar76/attested-memory](https://github.com/alexar76/attested-memory) (`clients/python`).
