"""
1.25.1: o registro das conexões com o Got It! (troca.prumo) fica na biblioteca, que costuma estar numa nuvem.
Uma cópia local selada, fora da biblioteca, faz uma cópia antiga reposta pela nuvem não trazer de volta um
parceiro desconectado (auditoria A-6 do Got It!, o que faltava no Prumo).
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import envelope as E  # noqa: E402
import exchange  # noqa: E402

VID = "ab" * 16
PEER_VID = "cd" * 16


def _ex(tmp: Path, local: bool = True) -> exchange.Exchange:
    # seal/unseal de mentira: o que importa aqui é onde e como os registros se juntam
    return exchange.Exchange("prumo", VID, tmp / "nuvem" / ".prumo" / "troca.prumo", seal=lambda b: b"S" + b,
                             unseal=lambda b: b[1:], folder=tmp / "envios",
                             local_copy=(tmp / "local" / "troca" / f"{VID}.prumo") if local else None)


def test_old_cloud_copy_does_not_bring_back_a_disconnected_partner(tmp_path):
    peer = E.Identity.new().card("gotit", PEER_VID)
    ex = _ex(tmp_path)
    ex.connect(peer)
    old = tmp_path / "antiga.prumo"
    shutil.copyfile(ex.store, old)                       # a nuvem guardou esta versão
    ex.disconnect(peer)
    assert ex.partner("gotit") is None
    shutil.copyfile(old, ex.store)                       # e a repôs depois (ou alguém com acesso à conta)
    again = _ex(tmp_path)
    assert again.partner("gotit") is None
    # o registro da nuvem também volta a ter a desconexão
    assert _ex(tmp_path, local=False).partner("gotit") is None


def test_reconnecting_on_purpose_still_works(tmp_path):
    peer = E.Identity.new().card("gotit", PEER_VID)
    ex = _ex(tmp_path)
    ex.connect(peer)
    ex.disconnect(peer)
    ex.connect(peer)
    assert _ex(tmp_path).partner("gotit")["vault_id"] == PEER_VID


def test_connection_made_on_another_computer_arrives(tmp_path):
    """O que outro computador fez pela nuvem continua chegando: a cópia local só soma, não esconde."""
    peer = E.Identity.new().card("gotit", PEER_VID)
    ex = _ex(tmp_path)
    ex.my_card()                                         # cria o registro e a cópia local
    other = _ex(tmp_path, local=False)                   # o outro computador (sem a cópia local daqui)
    other.connect(peer)
    assert _ex(tmp_path).partner("gotit")["vault_id"] == PEER_VID


def test_without_local_copy_behaves_as_before(tmp_path):
    ex = _ex(tmp_path, local=False)
    card = ex.my_card()
    assert card["vault_id"] == VID and ex.store.is_file()
    assert not (tmp_path / "local").exists()
