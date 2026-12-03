# Formato "Cofre Prumo v1"

Especificação do cofre da biblioteca do Prumo PDF, comum ao Windows e ao iPhone. A implementação de
referência é `app/vault.py`; os vetores de teste ficam em `tests/data/cofre_v1/` (senha, chave de
recuperação e o SHA-256 do conteúdo esperado em `vetores.json`).

Todos os números inteiros do formato binário são little-endian, exceto o número do bloco dentro do nonce
(big-endian). Base64 é o padrão (RFC 4648, com `=`).

## Primitivas

| Uso | Algoritmo |
| --- | --- |
| Cifra | AES-256-GCM, nonce de 12 bytes, etiqueta de 16 bytes |
| Senha → chave | Argon2id (RFC 9106), saída de 32 bytes |
| Chave de recuperação → chave | HKDF-SHA256 (RFC 5869), saída de 32 bytes |
| Chaves derivadas da mestra | HKDF-SHA256, sal = id do cofre (16 bytes), info = `cofre-prumo v1 <finalidade>` |

Finalidades usadas: `arquivos` (embrulha as chaves de cada arquivo), `controle` (valor de conferência),
`local miniaturas` e `local texto` (dados que ficam só no aparelho).

## Arquivo de chaves `.prumo/cofre.prumo`

JSON em UTF-8. Sincroniza com a biblioteca.

```json
{
 "format": "cofre-prumo", "version": 1,
 "vault_id": "<32 dígitos hexadecimais (UUID sem hífens)>",
 "created": "AAAA-MM-DDTHH:MM:SSZ",
 "check": "<base64 dos 16 primeiros bytes de HKDF(mestra, info 'cofre-prumo v1 controle')>",
 "password": {"kdf": "argon2id", "memory_kib": 65536, "iterations": 3, "lanes": 1,
              "salt": "<16 bytes>", "nonce": "<12 bytes>", "wrapped": "<mestra cifrada + etiqueta>"},
 "recovery": {"kdf": "hkdf-sha256", "salt": "<16 bytes>", "nonce": "<12 bytes>", "wrapped": "<...>"}
}
```

- `password.wrapped` = AES-256-GCM(chave = Argon2id(senha em UTF-8, sal, parâmetros), mestra), com dados
  autenticados (AAD) = JSON canônico (chaves em ordem, separadores `,` e `:` sem espaços) de
  `{"format", "version", "vault_id", "wrap": "password", "kdf", "memory_kib", "iterations", "lanes", "salt"}`.
- `recovery.wrapped` = AES-256-GCM(chave = HKDF-SHA256(20 bytes da chave de recuperação, sal,
  info `cofre-prumo v1 recuperacao`), mestra), com AAD = JSON canônico de
  `{"format", "version", "vault_id", "wrap": "recovery", "kdf", "salt"}`.
- A mestra tem 32 bytes aleatórios. Trocar a senha só refaz `password`; nenhum arquivo muda.
- Leitores devem recusar parâmetros fora de: memória de 8 MiB a 4 GiB, 1 a 64 passadas, 1 a 64 vias.

## Chave de recuperação

20 bytes aleatórios (160 bits), mostrados uma vez. Texto: Base32 (alfabeto `A–Z2–7`) dos 20 bytes, 32
caracteres em 8 grupos de 4, mais um grupo de conferência = os 4 primeiros caracteres do Base32 de
SHA-256("cofre-prumo recuperacao" ‖ 20 bytes). Grupos separados por hífen. Ao ler, ignorar maiúsculas,
espaços e hífens e trocar 0→O, 1→I, 8→B.

## Arquivo de documento `.prumo`

| Deslocamento | Tamanho | Campo |
| --- | --- | --- |
| 0 | 8 | magia `PRUMOCF` + byte 0x01 (versão) |
| 8 | 16 | id do cofre |
| 24 | 16 | id do arquivo (aleatório a cada gravação) |
| 40 | 4 | tamanho do bloco (1 048 576) |
| 44 | 12 | nonce da chave do arquivo |
| 56 | 48 | chave do arquivo (32 bytes) cifrada + etiqueta |
| 104 | 4 | tamanho dos metadados cifrados (com etiqueta), até 1 MiB |
| 108 | 12 | nonce dos metadados |
| 120 | n | metadados cifrados |
| 120+n | ... | blocos |

- Chave do arquivo: 32 bytes aleatórios, nova a cada gravação. Embrulhada com AES-256-GCM pela chave
  derivada `arquivos`, AAD = bytes 0–43 do cabeçalho.
- Metadados: JSON (UTF-8) cifrado com a chave do arquivo, AAD = bytes 0–119 do cabeçalho. Campos usados:
  `name` (nome original), `modified`, `added` (segundos desde 1970), `zone` (texto do Zone.Identifier, se o
  arquivo veio da internet), `kind` (`biblioteca`, `resumo`).
- Conteúdo: blocos de 1 MiB (o último pode ser menor ou vazio; sempre há pelo menos um bloco). Cada bloco =
  AES-256-GCM(chave do arquivo, nonce, bloco, AAD = id do arquivo), com nonce = número do bloco (8 bytes,
  big-endian) ‖ 00 00 00 ‖ marca de último bloco (01 no último, 00 nos outros). Assim, trocar, reordenar,
  duplicar ou cortar blocos falha na etiqueta.

## O que mais fica no cofre

- `.prumo/biblioteca.prumo`: os metadados da biblioteca (o antigo `library.json`) no formato de documento.
- `.prumo/resumos/*.json`: no formato de documento.
- Nomes de arquivos e pastas continuam visíveis (decisão 2 do projeto). A extensão passa a `.prumo`.
- Dados locais de cada aparelho (miniaturas, texto extraído): `PRL1` ‖ nonce (12) ‖ AES-256-GCM(chave
  derivada `local <finalidade>`, dados, AAD = finalidade em UTF-8). Não sincronizam.
