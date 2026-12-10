"""
Envelope Color v1 (envio cifrado entre o Got It! e o Prumo PDF): o mesmo teste nos dois apps.

Os vetores em tests/data/envelope_v1 foram gerados uma vez pelo envelope.py e são os mesmos no Got It! e no
Prumo (Windows e, depois, iPhone): um envelope feito por um app tem de abrir no outro. As chaves privadas dos
vetores são só de teste.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import envelope as E  # noqa: E402
import exchange  # noqa: E402

DATA = ROOT / "tests" / "data" / "envelope_v1"


def _vectors():
    return json.loads((DATA / "vetores.json").read_text(encoding="utf-8"))


def test_vectors_open_on_both_sides():
    v = _vectors()
    assert E.pairing_code(v["gotit"]["card"], v["prumo"]["card"]) == v["pairing_code"]
    assert E.pairing_code(v["prumo"]["card"], v["gotit"]["card"]) == v["pairing_code"]
    for env in v["envelopes"]:
        side = v[env["to"]]
        me = E.Identity.from_bytes(base64.b64decode(side["identity"]))
        assert me.card(env["to"], side["vault_id"]) == side["card"]
        opened = E.open_envelope((DATA / env["file"]).read_bytes(), me, side["vault_id"])
        assert hashlib.sha256(opened.data).hexdigest() == env["sha256"]
        assert opened.meta == env["meta"]
        assert opened.sender["app"] == env["meta"]["from_app"]


def _pair():
    a, b = E.Identity.new(), E.Identity.new()
    va, vb = uuid.uuid4().hex, uuid.uuid4().hex
    ca, cb = a.card("gotit", va), b.card("prumo", vb)
    a.add_partner(cb)
    b.add_partner(ca)
    return a, b, ca, cb, va, vb


def test_round_trip_and_every_change_is_refused():
    a, b, ca, cb, va, vb = _pair()
    data = bytes(range(256)) * 9000                       # mais de um bloco
    blob = E.seal_envelope(data, {"name": "x.pdf"}, a, ca, cb)
    assert E.open_envelope(blob, b, vb).data == data
    assert E.peek(blob) == (va, vb)
    for pos in (8, 30, 45, 57, 70, 139, 150, 205, 215, 230, len(blob) - 1):
        bad = bytearray(blob)
        bad[pos] ^= 1
        with pytest.raises(E.EnvelopeError):
            E.open_envelope(bytes(bad), b, vb)
    with pytest.raises(E.EnvelopeError):                  # último bloco cortado
        E.open_envelope(blob[:-(E.CHUNK + E.TAG)], b, vb)
    with pytest.raises(E.NotForThisVault):
        E.open_envelope(blob, b, uuid.uuid4().hex)
    stranger = E.Identity.new()
    with pytest.raises(E.UnknownSender):
        E.open_envelope(blob, stranger, vb)
    impostor = E.Identity.new()                           # mesmo id de cofre, outras chaves: assinatura não confere
    fake = E.seal_envelope(data, {"name": "x.pdf"}, impostor, impostor.card("gotit", va), cb)
    with pytest.raises(E.EnvelopeDamaged):
        E.open_envelope(fake, b, vb)
    with pytest.raises(E.NotEnvelope):
        E.open_envelope(b"%PDF-1.7", b, vb)


def test_identity_survives_saving_and_cards_are_checked():
    a, b, ca, cb, va, vb = _pair()
    again = E.Identity.from_bytes(a.to_bytes())
    assert again.card("gotit", va) == ca and again.partner(vb, "prumo")["kx"] == cb["kx"]
    with pytest.raises(E.EnvelopeError):
        E.card_from_bytes(b'{"format":"cartao-color","version":1,"app":"outro"}')
    with pytest.raises(E.EnvelopeError):
        E.Identity.from_bytes(b"lixo")
    assert E.safe_name("..\\..\\x:y.pdf") == "x-y.pdf" and E.safe_name("CON.pdf") == "Documento.pdf"


def test_exchange_folder_pairing_and_sending(tmp_path):
    folder = tmp_path / "Envios cifrados"
    g = exchange.Exchange("gotit", uuid.uuid4().hex, tmp_path / "g" / "troca", bytes, bytes, folder)
    p = exchange.Exchange("prumo", uuid.uuid4().hex, tmp_path / "p" / "troca", bytes, bytes, folder)
    assert g.partner("prumo") is None and not g.has_identity()
    g.publish_card()
    p.publish_card()
    cg, cp = p.published_card("gotit"), g.published_card("prumo")
    assert g.code_with(cp) == p.code_with(cg)
    g.connect(cp)
    p.connect(cg)
    sent = g.send(b"%PDF-1.7 nota", "Nota: reunião.pdf", g.partner("prumo"))
    assert sent.parent == folder and sent.suffix == ".prumoenv" and exchange.is_envelope_path(sent)
    assert b"nota" not in sent.read_bytes()
    opened = p.receive(sent)
    assert opened.data == b"%PDF-1.7 nota" and opened.meta["name"] == "Nota- reunião.pdf"
    # o registro guardado volta igual
    p2 = exchange.Exchange("prumo", p.vault_id, p.store, bytes, bytes, folder)
    assert p2.partner("gotit")["vault_id"] == g.vault_id
    p2.disconnect(p2.partner("gotit"))
    with pytest.raises(E.UnknownSender):
        p2.receive(sent)
