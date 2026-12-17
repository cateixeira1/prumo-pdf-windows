# Formato "Envelope Color v1"

Envio cifrado de um documento entre os cofres dos apps da Color Software: do Got It! para o Prumo PDF e do
Prumo PDF para o Got It!. O mesmo documento está em `docs/envelope-color-v1.md` nos dois projetos. A
implementação de referência é `app/envelope.py` (formato) e `app/exchange.py` (guarda das chaves, pasta de
troca), arquivos iguais no Got It! para Windows e no Prumo PDF para Windows. Os vetores de teste ficam em
`tests/data/envelope_v1/` nos dois projetos (as chaves privadas desses vetores são só de teste).

Inteiros little-endian, como nos cofres. Base64 padrão (RFC 4648, com `=`). JSON canônico = chaves em ordem,
separadores `,` e `:` sem espaços, UTF-8 sem escapes.

## Primitivas

| Uso | Algoritmo |
| --- | --- |
| Embrulho da chave do arquivo | HPKE (RFC 9180), modo base, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM, uma mensagem só (saída: chave encapsulada de 32 bytes + texto cifrado de 48) |
| Assinatura do remetente | Ed25519 (RFC 8032) |
| Conteúdo e metadados | AES-256-GCM, chave do arquivo de 32 bytes aleatórios, nova a cada envio |

O modo autenticado do HPKE não é usado porque a biblioteca `cryptography` (Python, 48.0 ou mais nova) só
oferece o modo base; a assinatura Ed25519 faz esse papel.

## Identidade de troca

Cada cofre tem um par X25519 (receber) e um par Ed25519 (assinar), criados na primeira conexão. Ficam num
registro guardado dentro do próprio cofre:

- Prumo: `.prumo/troca.prumo`, no formato de documento do Cofre Prumo v1, metadados `{"kind": "troca"}`. Como a
  biblioteca sincroniza, o Prumo do Windows e o do iPhone usam a mesma identidade. Desligar o cofre apaga o
  registro.
- Got It!: `troca.gotit` na pasta de dados, no formato de campo do cofre-gotit v1: `GIR1` ‖ nonce (12) ‖
  AES-256-GCM(chave `registros`, registro, dados autenticados = `troca`).

Conteúdo do registro (JSON canônico):

```json
{"format": "troca-color", "version": 1, "kx": "<32 bytes, X25519 privada>", "sig": "<32 bytes, Ed25519 privada>",
 "partners": [<cartão> + {"paired": <segundos desde 1970>}, ...],
 "removed": [{"vault_id": "<32 hex>", "app": "prumo" | "gotit", "at": <segundos desde 1970>}, ...]}
```

No máximo 64 parceiros e 256 desconexões. `removed` (17/12/2026, auditoria A-6) só aparece quando há alguma
desconexão; registros sem ela continuam iguais byte a byte e os apps antigos a ignoram.

- Desconectar tira o parceiro e grava a desconexão com `at` = o maior entre agora e `paired + 1`.
- Conectar de novo apaga a desconexão daquele cofre e app e usa `paired` = o maior entre agora e `at + 1`.
- Juntar dois registros do mesmo cofre (Got It!, pela nuvem): de cada cofre e app fica o pareamento mais novo e a
  desconexão mais nova; o parceiro sai se a desconexão for igual ou mais nova que o pareamento. Assim uma cópia
  antiga do registro reposta na nuvem não reconecta quem foi desconectado.

## Cartão

O que um app mostra ao outro para conectar (JSON canônico):

```json
{"format": "cartao-color", "version": 1, "app": "prumo" | "gotit", "vault_id": "<32 dígitos hexadecimais>",
 "kx": "<32 bytes, X25519 pública>", "sig": "<32 bytes, Ed25519 pública>"}
```

Impressão de um cartão: SHA-256(`cartao-color v1 impressao` ‖ `\n` ‖ cartão em JSON canônico); os 16 primeiros
bytes como inteiro sem sinal (big-endian), módulo 10²⁴, em 24 algarismos (zeros à esquerda), em 6 grupos de 4
separados por espaço.

Código de conferência: as impressões dos dois cartões, em ordem crescente (como texto), uma por linha (48
algarismos). Os dois apps mostram o código e o parceiro só é guardado depois de o usuário confirmar que é igual
nas duas telas. Cada linha depende de um cartão só: para passar pela conferência, quem trocar os cartões no
caminho precisa de um cartão com a mesma impressão de um cartão verdadeiro (segunda pré-imagem, cerca de 2^80
tentativas). Um código único calculado dos dois cartões juntos exigiria só uma colisão (cerca de 2^40), porque o
atacante escolhe um cartão falso de cada lado (achado X-2 da auditoria de dezembro de 2026).

## Arquivo de envelope

Extensão pelo destino: `.prumoenv` (abre no Prumo PDF) e `.gotitenv` (abre no Got It!).

| Deslocamento | Tamanho | Campo |
| --- | --- | --- |
| 0 | 8 | magia `COLRENV` + byte 0x01 (versão) |
| 8 | 16 | id do cofre remetente |
| 24 | 16 | id do cofre destinatário |
| 40 | 16 | id do arquivo (aleatório) |
| 56 | 4 | tamanho do bloco (1 048 576) |
| 60 | 80 | HPKE: chave encapsulada (32) ‖ chave do arquivo cifrada (48) |
| 140 | 64 | assinatura Ed25519 dos bytes 0–139, pela chave `sig` do remetente |
| 204 | 4 | tamanho dos metadados cifrados (com a etiqueta), até 1 MiB |
| 208 | 12 | nonce dos metadados |
| 220 | n | metadados cifrados |
| 220+n | … | blocos |

- HPKE: destinatário = chave `kx` do cartão do parceiro; `info` = `envelope-color v1` ‖ bytes 0–59; dados
  autenticados vazios.
- Metadados: JSON cifrado com a chave do arquivo, dados autenticados = bytes 0–219. Campos: `name` (nome do
  arquivo, só o nome), `kind` (`pdf`), `from_app`, `from_version`, `sent` (segundos desde 1970), `sha256` (do
  conteúdo) e `zone` (texto do Zone.Identifier, opcional).
- Conteúdo: até 1 GiB (o limite de PDF do Got It!). Quem abre lê o arquivo aos blocos e recusa, antes de
  decifrar, envelope cujo tamanho daria mais que isso (achado X-3 da auditoria).
- Blocos: como nos dois cofres. Cada bloco de até 1 MiB = AES-256-GCM(chave do arquivo, nonce, bloco, dados
  autenticados = id do arquivo), nonce = número do bloco (8 bytes, big-endian) ‖ 00 00 00 ‖ 01 no último bloco
  (00 nos outros). Sempre há pelo menos um bloco.

## Abrir

1. Magia e versão; o destinatário tem de ser o cofre aberto.
2. O remetente tem de estar entre os parceiros (pelo id do cofre).
3. Assinatura conferida com a chave `sig` guardada no pareamento (nunca com uma chave do próprio envelope).
4. HPKE, metadados, blocos e o SHA-256 do conteúdo. Qualquer falha recusa o envelope inteiro.
5. O documento entra no cofre do destinatário (regravado com a chave dele) e o envelope é apagado.

## Pasta de troca

`Documentos\Color Software\Envios cifrados`. Fica fora das pastas dos apps porque o Prumo da Microsoft Store
(MSIX) e o Got It! não enxergam a pasta de dados um do outro. Nela ficam só os cartões (`cartao-prumo.json`,
`cartao-gotit.json`, chaves públicas) e os envelopes. O cartão na pasta não é confiável por si: vale o código
conferido pelo usuário.

## Limites conhecidos

- Sem sigilo futuro: quem obtiver a chave `kx` de um cofre lê envelopes antigos que ainda existam. Por isso o
  envelope é apagado ao ser importado.
- Só recebe com o cofre destrancado; o envelope espera na pasta.
- Não é pós-quântico. A versão do formato (byte 7) permite trocar o KEM por um híbrido com ML-KEM depois.
