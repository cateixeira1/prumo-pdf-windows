"""
Envios cifrados entre o Prumo PDF e o Got It! (1.23.0, Envelope Color v1).

O formato está em envelope.py e a guarda das chaves em exchange.py (os dois arquivos são os mesmos no Got It!).
Aqui fica a conversa com o usuário:
- Ajustes › Cofre › Conectar ao Got It!: os dois apps mostram o mesmo código; só com a confirmação do usuário
  o cofre do Got It! passa a ser um parceiro.
- Compartilhar › Enviar ao Got It!: o PDF sai cifrado para o cofre do Got It! (Documentos › Color Software ›
  Envios cifrados) e o Windows abre o envio no Got It!.
- Um envio do Got It! (.prumoenv) aberto pelo Windows entra direto na biblioteca, cifrado pelo cofre do Prumo, e
  o envio é apagado.
"""

from __future__ import annotations

from pathlib import Path

import envelope
import exchange
import vault
from i18n import tr, trf, trn

APP, PEER = "prumo", "gotit"
STORE_NAME = "troca.prumo"


def local_copy(vault_id: str) -> Path:
    """Cópia local do registro das conexões, fora da biblioteca (que a nuvem sincroniza)."""
    import library
    return library.local_data_dir() / "troca" / f"{vault_id}.prumo"


def exchange_for(app) -> exchange.Exchange | None:
    """As conexões do cofre aberto (None sem cofre)."""
    v = app.lib.vault
    if v is None or not v.unlocked:
        return None
    ex = getattr(app, "_exchange", None)
    if ex is None or ex.vault_id != v.vault_id:
        # 1.25.1 (A-6): a biblioteca costuma estar numa nuvem; a cópia local, fora dela, faz uma cópia antiga do
        # registro reposta pela nuvem não desfazer uma desconexão feita neste computador.
        ex = exchange.Exchange(APP, v.vault_id, app.lib.meta_dir / STORE_NAME,
                               seal=lambda b: v.seal(b, {"kind": "troca"}), unseal=v.open,
                               local_copy=local_copy(v.vault_id))
        app._exchange = ex
    return ex


def _need_vault(app) -> exchange.Exchange | None:
    from ios_kit import alert
    ex = exchange_for(app)
    if ex is None:
        alert(app, "Ligue o cofre primeiro",
              "Os envios cifrados entre o Prumo e o Got It! usam o cofre dos dois apps. Ligue o cofre em "
              "Ajustes › Cofre.", [("OK", "default")])
    return ex


def connect(app) -> bool:
    """Ajustes › Cofre › Conectar ao Got It!."""
    from ios_kit import alert
    ex = _need_vault(app)
    if ex is None:
        return False
    current = ex.partner(PEER)
    if current is not None:
        idx = alert(app, "Conectado ao Got It!",
                    trf("O cofre do Got It! ({}) está conectado a este. Os envios entre os dois apps saem cifrados.",
                        current["vault_id"][:8]),
                    [("Fechar", "cancel"), ("Desconectar", "destructive"), ("Conectar de novo", "default")])
        if idx == 1:
            ex.disconnect(current)
            app.toast("Got It! desconectado.")
            return False
        if idx != 2:
            return True
    app.attempt(ex.publish_card)
    card = ex.published_card(PEER)
    if card is None:
        alert(app, "Conectar ao Got It!",
              tr("No Got It!, ligue o cofre e escolha Ajustes › Segurança › Conectar ao Prumo PDF. Depois volte aqui e "
                 "escolha Conectar ao Got It! de novo."), [("OK", "default")])
        return False
    code = ex.code_with(card)
    idx = alert(app, "Conectar ao Got It!?",
                tr("Confira se o Got It! mostra exatamente este código:") + "\n\n" + code + "\n\n" +
                tr("Se o código for diferente, não conecte: alguém pode ter trocado o cartão de conexão."),
                [("Cancelar", "cancel"), ("O código é igual", "default")])
    if idx != 1:
        return False
    if app.attempt(lambda: ex.connect(card)):
        app.toast("Got It! conectado: os envios entre os dois apps saem cifrados.")
        return True
    return False


def status_text(app) -> str | None:
    ex = exchange_for(app)
    if ex is None:
        return None
    p = ex.partner(PEER)
    return trf("Conectado ao cofre do Got It! ({}).", p["vault_id"][:8]) if p else None


def send(app, items) -> None:
    """Compartilhar › Enviar ao Got It!: cada PDF vira um envio cifrado para o cofre do Got It!."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from ios_kit import alert
    ex = _need_vault(app)
    if ex is None or not items:
        return
    peer = ex.partner(PEER)
    if peer is None:
        if alert(app, "Conectar ao Got It!?",
                 "Para mandar PDFs cifrados, conecte antes o cofre do Prumo ao cofre do Got It! (uma vez só).",
                 [("Cancelar", "cancel"), ("Conectar", "default")]) != 1 or not connect(app):
            return
        peer = ex.partner(PEER)
        if peer is None:
            return
    made: list[Path] = []

    def run():
        for it in items:
            data = vault.read_doc(it.path)
            made.append(ex.send(data, f"{it.name}.pdf", peer, {"from_version": _version()}))
    if not app.attempt(run, "Cifrando para o Got It!…") or not made:
        return
    for p in made:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
    app.toast(trn(len(made), "PDF enviado ao Got It!, cifrado.", "{} PDFs enviados ao Got It!, cifrados."),
              "Mostrar", lambda: app.reveal(made[0]))


def _version() -> str:
    try:
        import core
        return str(core.APP_VERSION)
    except (ImportError, AttributeError):
        return ""


def is_envelope(path) -> bool:
    return exchange.is_envelope_path(path)


def receive(app, paths) -> list:
    """Envios do Got It! abertos pelo Windows: entram na biblioteca, cifrados, e o envio é apagado."""
    import winsys
    from ios_kit import alert
    paths = [Path(p) for p in paths]
    if not paths:
        return []
    ex = exchange_for(app)
    if ex is None:
        alert(app, "Envio cifrado do Got It!",
              "Para receber envios cifrados, ligue o cofre do Prumo (Ajustes › Cofre) e conecte-o ao Got It!.",
              [("OK", "default")])
        return []
    items = []
    for p in paths:
        try:
            opened = ex.receive(p)
        except envelope.UnknownSender:
            if alert(app, "Envio de um cofre não conectado",
                     "Este envio veio de um cofre do Got It! que não está conectado ao Prumo. Conecte os dois e abra "
                     "o envio de novo.", [("Agora não", "cancel"), ("Conectar", "default")]) == 1:
                connect(app)
            continue
        except (envelope.EnvelopeError, OSError) as exc:
            alert(app, "Não foi possível abrir o envio", tr(str(exc)) if isinstance(exc, envelope.EnvelopeError)
                  else tr("O arquivo não pôde ser lido."), [("OK", "default")])
            continue
        name = envelope.safe_name(opened.meta.get("name"))
        if not name.lower().endswith(".pdf") or opened.data[:5] != b"%PDF-":
            alert(app, "Não foi possível abrir o envio", "O envio não é um PDF.", [("OK", "default")])
            continue
        zone = winsys.read_zone(p)
        if zone is None and isinstance(opened.meta.get("zone"), str):
            zone = opened.meta["zone"]
        res = {}
        if app.attempt(lambda: res.setdefault("item", app.lib.import_bytes(
                opened.data, name, "", {"origin": "gotit"}, zone))) and res.get("item") is not None:
            items.append(res["item"])
            try:
                p.unlink()
            except OSError:
                pass
    return items
