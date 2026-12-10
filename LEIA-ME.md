# Prumo PDF para Windows

Aplicativo para Windows que roda inteiramente no seu computador, sem enviar arquivos para a internet, sem coletar dados e sem custo por uso. A partir da versão 1.1.0, a aparência e a organização são as mesmas do Prumo PDF para iPhone.

- **Tela inicial com tudo:** as listas (Todos os PDFs, Recentes, Sem OCR, Com OCR, Favoritos, Pastas) e todas as ferramentas (Ler, Fazer OCR, Organizar, Incluir, Remover e Extrair páginas, Dividir, Combinar). Cada ferramenta pergunta qual PDF usar: um arquivo do computador ou um que já está no Prumo, filtrando por aba ou pasta.
- **Cartões de PDF** com a estrela de favorito (clique para preencher e mandar para Favoritos) e os três pontos ⋮ no canto inferior direito, que abrem as opções (o botão direito do mouse continua funcionando).
- **Pastas:** ao criar uma, já dá para adicionar PDFs do computador ou de qualquer parte do Prumo (outra pasta, Todos os PDFs, Favoritos…), movendo ou copiando.
- **Leitor próprio**, com zoom e troca entre o original e a cópia com OCR, sem precisar abrir outro programa:
  - **à esquerda, as miniaturas das páginas** (como no Word): rolam com o mouse e um clique leva à página;
  - **seleção de texto com o mouse** (dois cliques selecionam a palavra; Ctrl+C copia). Ao soltar o mouse, aparece uma **barrinha como a do Word**: **Destacar** (passando o mouse, abrem todas as cores; a lista fica aberta enquanto o mouse estiver no botão ou nas cores e some ao escolher uma), **Copiar**, **Tirar destaque** (só aparece se parte do trecho já estiver destacada) e **Adicionar ao resumo**;
  - **botão direito arrastado sobre o texto** destaca com a última cor usada (amarelo, se ainda não escolheu nenhuma). Um clique simples com o botão direito, sem arrastar, continua abrindo o menu;
  - **desfazer e refazer:** as setas ← e → no alto, logo depois da divisória das miniaturas (ou Ctrl+Z e Ctrl+Y / Ctrl+Shift+Z), desfazem e refazem destaques, troca de cor, trechos levados ao resumo e, quando feitos pelo leitor, corte, giro, numeração e inclusão de páginas;
  - **à direita, o painel**: cores de destaque (amarelo, verde, azul, rosa e laranja), borracha e botões para todas as funções do app. Escolha a cor e arraste sobre o texto. O destaque fica gravado no próprio PDF, como anotação padrão, e aparece no Adobe, no Edge, no Chrome e no iPhone. O botão direito sobre um destaque apaga ou muda a cor;
  - **Adicionar ao resumo deste PDF**: o trecho selecionado vai para “Nome - resumo.pdf”, na mesma pasta, com “Trecho extraído da página 10” (ou “das páginas 10-11”) embaixo, em letra menor. Cada trecho novo entra no fim do mesmo resumo.
- **Cortar e girar páginas:** a página aparece inteira com uma moldura que se arrasta pelas bordas (ou margens em milímetros, ou “Margens automáticas”); girar 90° ou 180°; vale para esta página, todas, pares, ímpares ou um trecho. O corte usa o recorte padrão do PDF: nada é apagado, e “Página inteira” desfaz.
- **Numerar páginas:** seis posições, formatos “1”, “Página 1”, “Página 1 de 12”, “1/12” e “- 1 -”, número inicial, a partir de qual página e tamanho da letra. O número vira texto de verdade na página.
- **Preencher formulário (1.16):** na tela inicial, na tela do PDF, no menu ⋮ e no painel do leitor. Em PDF com campos (AcroForm), os campos aparecem em azul-claro e se preenchem ali mesmo: texto (inclusive de várias linhas e em quadradinhos), caixa de marcar, opção, lista suspensa e lista. Em PDF sem campos (formulário escaneado ou impresso), clique na página para escrever numa caixa de texto, ou ponha ✓, ✗ ou ●; as caixas se arrastam, dois cliques editam e Delete apaga. A barra de formatação é a mesma do Got It! (fonte Helvetica, Times ou Courier, tamanho, negrito e cor). **Salvar** grava tudo no próprio PDF: os valores vão para os campos, com o desenho pronto, e as caixas viram anotações de texto padrão, que aparecem no Acrobat, no Edge, no Chrome e no iPhone e continuam editáveis (“Desfazer última alteração” volta ao que era). **Finalizar** cria uma cópia “- preenchido” em que tudo vira parte da página e não muda mais; o original continua editável. Limites: as fontes padrão do PDF só têm as letras do Windows-1252 (português, inglês, espanhol, francês, alemão e línguas nórdicas), e o Prumo avisa quando uma letra não pode ser gravada; formulários XFA (do Adobe LiveCycle) só se preenchem no Acrobat, e no Prumo dá para escrever por cima com caixas de texto; PDF assinado ou com senha não é preenchido (a assinatura deixaria de valer).
- **Segurança (1.17):** senha de PDF com no mínimo 12 caracteres e botão **Gerar senha** (20 caracteres aleatórios, copiados sem entrar no histórico da área de transferência do Windows e apagados de lá em 1 minuto); a senha do Prumo espera cada vez mais depois de 5 erros seguidos e o Prumo trava junto com o Windows (Win+L, suspender); opção **Esconder o Prumo em capturas e compartilhamentos de tela** (Ajustes › Segurança); aviso e confirmação antes de converter pelo Office um arquivo baixado da internet, com a **conversão segura** (sem o Office) para .docx; confirmação antes de abrir arquivos de outro computador da rede (`\\servidor\...`); restauração de .zip com limite de espaço em disco. Por dentro: a versão instalada ignora variáveis de ambiente de teste e de plug-ins do Qt, não procura DLLs nem o LibreOffice e o Tesseract nas pastas do PATH, recusa DLLs vindas da rede; o canal que mantém uma janela só confere que do outro lado está o PrumoPDF.exe do mesmo usuário.
- **Seleção com o mouse:** clicar e arrastar desenha um retângulo que seleciona vários PDFs (nas listas, nas pastas e ao escolher PDFs) ou várias páginas (Remover, Extrair e Organizar). Ctrl soma à seleção.
- **Modo leitor (Texto):** só o texto (do OCR ou do próprio PDF), em parágrafos, numa coluna confortável; letra maior ou menor (A−/A+), fonte com ou sem serifa e fundo branco, sépia ou escuro. Tem as mesmas funções do modo Página: miniaturas, barrinha de seleção, cores e borracha, botão direito arrastado, desfazer e refazer, resumo, busca e o painel com todas as ferramentas. Os destaques feitos no texto vão para o PDF e aparecem também no modo Página (e vice-versa). Páginas com baixa confiança no OCR aparecem marcadas.
- **Busca dentro do PDF (Ctrl+F)**, nas páginas e no modo leitor: não precisa de acentos nem maiúsculas (“indenizacao” acha “Indenização”), destaca todas as ocorrências e anda entre elas com Enter / Shift+Enter ou F3.
- **Organizar páginas:** arraste para mudar a ordem (a lista rola sozinha perto das bordas), gire, exclua, desfaça; Ctrl+roda do mouse muda o tamanho das miniaturas. Para ler uma página, clique na lupa que aparece sobre ela (ou dois cliques, ou Espaço): ela abre grande ali mesmo, já com o giro, e as setas passam para as outras.
- **Incluir páginas** de outro PDF (ou do próprio): todas ou trechos como 5-15, no início, no fim ou depois de uma página.
- **Corrigir páginas curvas:** fotos de livros e revistas (página curvada perto da lombada), papel ondulado ou dobrado ficam com o texto reto, o que também melhora o OCR. Na tela do PDF, “Corrigir páginas curvas” mostra o antes e o depois e cria uma cópia “- corrigido” (só as páginas escolhidas mudam). Em Ajustes, dá para corrigir automaticamente as fotos ao converter. Usa o modelo UVDoc, que roda inteiramente no computador.
- **Segurança:** em Ajustes, uma **senha para abrir o Prumo** (bloqueia ao abrir, depois de um tempo sem uso e com Ctrl+L). Na tela do PDF, **Proteger com senha** cria uma cópia com a criptografia padrão de PDF (AES-256), que abre em qualquer leitor com a senha (letras, números e símbolos; a tela mostra a força da senha e tem “Mostrar a senha”); **Remover senha** cria uma cópia sem senha (sabendo a senha), para fazer OCR, organizar ou dividir. PDFs com senha aparecem com um cadeado e pedem a senha ao abrir no leitor. Ao proteger, dá para mandar o original sem senha para a Lixeira, **apagar de vez** ou manter; quando um PDF sai da biblioteca, o Prumo apaga também as miniaturas, o texto extraído e a versão de desfazer que guardava dele.
- **Proteção contra vírus e ransomware (1.15):** a conversão pelo Word, Excel e PowerPoint roda com **todas as macros desligadas** (e o LibreOffice, com um perfil sem macros); os programas do Windows são chamados pelo caminho completo da pasta do sistema; o **certificado A1** vai para o Windows com a chave **não exportável** (ver Assinatura digital). Em Ajustes › Proteção contra ransomware, o Prumo mostra se o **Acesso controlado a pastas** do Windows está ligado e, com a permissão de administrador, inclui a pasta dos PDFs nas pastas protegidas e se coloca entre os programas permitidos. O que um app não consegue fazer: se um programa malicioso já roda na sua conta do Windows, ele pode ler os mesmos arquivos que você, registrar o teclado e ver a tela; a proteção que vale nesse caso é a do Windows (atualizações, antivírus) e a criptografia de PDF com senha para arquivos sensíveis.
- **Correções de segurança (1.15.1):** o nome de um arquivo do Word, Excel ou PowerPoint não entra mais no texto do comando de conversão (um nome com aspas tipográficas podia ser executado como comando); a conversão de HTML e de .docx não busca imagens na internet nem em outras pastas do computador ou da rede, só as embutidas e as da pasta do próprio arquivo; o registro compartilhado da biblioteca (`.prumo/library.json`) só aceita identificadores no formato esperado; a montagem usa versões fixas, conferidas por SHA-256, das bibliotecas, do Tesseract e dos modelos de idioma. PDFs novos são analisados numa passada só, sem prender o leitor.
- **Converter em PDF:** fotos e imagens (JPG, PNG, HEIC do iPhone, TIFF de várias páginas, BMP, GIF, WebP), Word, Excel e PowerPoint (DOC, DOCX, RTF, ODT, XLS, XLSX, ODS, PPT, PPTX, ODP), texto (TXT, CSV) e HTML. Várias fotos podem virar um PDF só, uma por página A4, ou um PDF para cada; depois, o app pergunta se quer fazer o OCR. Os arquivos do Office são convertidos pelo próprio Office instalado (como o “Salvar como PDF”) ou, sem Office, pelo LibreOffice; sem nenhum dos dois, um .docx ainda é convertido de forma simplificada. Também dá para importar ou arrastar esses arquivos direto: eles viram PDF na hora.
- **Idiomas:** a interface está em português, inglês, espanhol, francês, alemão, japonês, chinês (simplificado e tradicional de Taiwan), norueguês, sueco, dinamarquês e finlandês, com todos os textos traduzidos em todos os idiomas (avisos, botões, menus, leitor, assinatura, nomes das cópias criadas como “- assinado” ou “- resumo”). Em Ajustes > Idioma do aplicativo, o padrão é seguir o idioma do Windows; a mudança vale na próxima abertura. Datas e números seguem o idioma escolhido, e o OCR, sem escolha feita, usa o mesmo idioma. Textos gravados dentro do PDF (carimbo da assinatura, resumo, numeração) saem no idioma do aplicativo; em japonês e chinês saem em inglês, porque as fontes padrão do PDF não têm esses caracteres. **As traduções pedem revisão por quem fala a língua.** Para desenvolvedores: os catálogos são `app/locales/<idioma>.json`; `python tools/i18n_strings.py` lista o que falta traduzir, e o teste `tests/test_i18n.py` falha se algum texto ficar sem tradução ou se aparecer português na tela em outro idioma.
- **OCR em vários idiomas:** em Ajustes > OCR, marque até 4 idiomas por documento (português, inglês, espanhol, francês, alemão, japonês, chinês simplificado e tradicional, norueguês, sueco, dinamarquês, finlandês. Na precisão máxima, idiomas sem modelo “best” usam o modelo padrão.
- **OCR em português:** só as páginas em imagem passam pelo OCR; páginas que já têm texto ficam como estão. O resultado é uma cópia com “- OCR” no nome, na mesma pasta. Páginas com baixa confiança são marcadas para revisão.
- **Remover, extrair, dividir em partes iguais e combinar.** Na divisão, um PDF de 200 páginas em 4 partes vira “Nome - Parte 1” a “Parte 4”.
- **Desfazer** a última alteração de páginas de cada PDF.
- **Comprimir PDF:** na tela inicial, no menu ⋮ de cada PDF, na tela do PDF e no painel do leitor. Duas opções: **média** (imagens acima de 150 dpi reduzidas para 150 dpi, JPEG de qualidade 75; preserva melhor a qualidade, bom para ler e imprimir) e **alta** (imagens reduzidas para 96 dpi, JPEG de qualidade 50; reduz bastante o tamanho, mas fotos e páginas escaneadas perdem nitidez). Texto, fontes, destaques e o texto do OCR não mudam; imagens com poucas cores (capturas de tela, gráficos) ficam sem perda. O original não muda: o Prumo cria “Nome - comprimido” na mesma pasta. PDF assinado ou com senha não é comprimido (a assinatura deixaria de valer). Exemplo medido num escaneado A4 a 300 dpi: média −81%, alta −92%.
- **Assinatura digital (PAdES):** na tela do PDF, **Assinar digitalmente**, com certificado **A1** (arquivo .pfx ou .p12: o Prumo entrega a chave ao Windows marcada como não exportável, no chip TPM quando o computador tem, e não guarda o arquivo nem as senhas; o Windows pede a senha da chave a cada assinatura) ou **A3** (token ou cartão: com o programa do fabricante instalado, o certificado aparece no Windows e o próprio programa pede o PIN). A assinatura pode aparecer como carimbo na página (primeira ou última, em um dos cantos) ou ficar invisível. **Depois de assinado, o PDF não pode mais ser alterado**: qualquer mudança (destaque, corte, numeração, páginas) invalida a assinatura. Por isso o Prumo assina uma cópia, “Nome - assinado”, e deixa o original como está; na cópia, as ferramentas de edição ficam desligadas e o cartão mostra “Assinado”. Uma segunda pessoa pode assinar a mesma cópia: a nova assinatura entra no próprio arquivo e as anteriores continuam válidas. A primeira assinatura é de certificação (DocMDP) e você escolhe o **nível de proteção**: **1** (nenhuma mudança, e ninguém mais assina), **2** (novas assinaturas e preenchimento de campos; é o padrão) ou **3** (também comentários e anotações). O padrão fica em Ajustes › Proteção do PDF assinado, com a explicação de cada nível, e dá para trocar na hora de assinar; PDF com mais de um campo de assinatura usa o nível 2 automaticamente e o Prumo confirma antes de assinar. Nenhum nível impede que outro programa grave uma alteração: a assinatura deixa de valer (ou é marcada como alterada) e leitores como o Adobe Acrobat avisam. O **A3** não precisa ser importado: o Prumo procura os certificados no Windows (Ajustes › Certificado A3 tem o botão “Procurar certificados no Windows”) e o Windows liga o token na hora de assinar. As assinaturas seguintes travam o próprio campo (FieldMDP): é o controle de mudanças que o Verificador de Conformidade do ITI (validar.iti.gov.br) exige para dar o resultado, e o Adobe Reader mostra quem certificou e quem assinou. Os certificados ficam em Ajustes › Assinatura digital.
- **Compartilhar:** copiar o arquivo para colar (Ctrl+V) no WhatsApp ou no e-mail, exportar uma cópia ou mostrar no Explorador.

Os PDFs ficam como arquivos comuns na pasta **Documentos › Prumo PDF** (dá para mudar em Ajustes).

- **Backup:** os Ajustes mostram se os PDFs estão só neste computador ou numa nuvem. Se o OneDrive, o Google Drive, o iCloud Drive ou o Dropbox estiverem instalados, um clique leva a biblioteca para lá (com backup automático). Também dá para fazer uma **cópia de segurança** completa (PDFs, pastas e favoritos) num pendrive ou HD externo e **restaurar** depois, sem duplicar arquivos. A cópia é uma pasta comum e abre também no Prumo para iPhone.
- **No Windows:** o Prumo aparece em **Abrir com** nos PDFs (sem trocar o seu leitor padrão) e, no botão direito de fotos e arquivos do Word, Excel e PowerPoint, em **Converter em PDF com o Prumo**. Com o Prumo já aberto, os arquivos vão para a mesma janela.

- **Ajustado a cada computador:** o Prumo não foi feito para uma máquina específica. Ao abrir, ele mede núcleos, memória e bateria (sem gravar nem enviar nada) e decide quanto pode usar:
  - **OCR:** lê várias páginas ao mesmo tempo, deixando um processador livre e respeitando a memória livre (num computador com pouca memória, uma página por vez). Na bateria, usa no máximo metade dos núcleos; com a economia de bateria ligada, uma página por vez. O OCR roda com **prioridade abaixo do normal**: quando você está em outro programa, o Windows atende o outro programa primeiro.
  - **Leitor e miniaturas:** guardam na memória só o que cabe (proporcional à memória do computador); as páginas são desenhadas no formato próprio do Qt, e a página pedida por último é desenhada primeiro (rolar rápido não fica esperando as páginas que já passaram).
  - **Cache de miniaturas no disco:** limpo sozinho (miniaturas sem uso há 90 dias e, no máximo, 1% do espaço livre, até 256 MB).
  - **Correção de páginas curvas:** usa os núcleos físicos (menos um, quando há mais de dois), sem deixar núcleos girando à toa.
  - **Biblioteca na nuvem:** a conferência de mudanças fica mais espaçada quando a biblioteca é grande ou quando o Prumo está em segundo plano.

A tela antiga (OCR em lote) continua disponível pelo atalho com `--classico`.

---

## 1. Instalar

O Prumo PDF é distribuído **só pela Microsoft Store** (desde a versão 1.20.0). Abra a Microsoft Store no Windows, procure **Prumo PDF** (publicado por Color Software) e clique em **Obter**.

- A Microsoft confere e assina cada versão antes de publicar: o Windows não mostra o aviso “O Windows protegeu o computador”, e um instalador falso com o nome do Prumo não passa por verdadeiro.
- As **atualizações chegam sozinhas pela Store**, como nos outros aplicativos. O Prumo em si continua sem acessar a internet.
- O **Tesseract** (o motor de OCR) vai dentro do pacote: nenhum outro instalador é executado.

**Quem usava o instalador antigo (PrumoPDF_Setup):** instale o Prumo pela Store e depois desinstale a versão antiga em Configurações › Aplicativos › Aplicativos instalados. Os PDFs ficam na mesma pasta (Documentos › Prumo PDF ou a nuvem escolhida) e não são afetados. A versão da Store avisa quando encontra a antiga, porque ela não recebe mais correções de segurança.

Para quem desenvolve: o GitHub Actions monta e testa o aplicativo a cada mudança e guarda, nos artefatos da execução (pedem login no GitHub), o pacote para enviar à Store (`PrumoPDF_<versão>_Store_sem_assinatura.msix`), um pacote de teste com o certificado dele e o instalador usado nos testes. Nada disso vai para a página Releases. O passo a passo do envio à Store está em `docs/microsoft-store.md`. O **GERAR_INSTALADOR.bat** continua gerando um instalador local, só para testes.

Depois disso, o programa funciona sem internet.

## 2. Usar

- **Importar:** cartão **Importar**, Ctrl+O, ou arraste PDFs (ou uma pasta) para a janela. Dentro de uma pasta, os PDFs arrastados entram nela.
- **Abrir um PDF:** clique no cartão. Os três pontos ⋮ no canto inferior direito (ou o botão direito do mouse) mostram o menu rápido; a estrela favorita.
- **Voltar:** botão redondo com a seta, Alt+←, Backspace ou o botão "voltar" do mouse.
- **Excluir** manda o arquivo para a Lixeira do Windows.
- **OCR:** na tela do PDF, cartão **OCR**. O andamento aparece no pé da janela; dá para continuar usando o programa.
- **Confiança:** para cada página que passou pelo OCR, o programa mostra a confiança média do Tesseract. Páginas abaixo de 85%, ou com mais de 10% das palavras com baixa confiança, são marcadas como **“Revisar”**. Esse número é a avaliação do próprio motor e não garante acerto: em documentos importantes, confira nomes, datas, números e valores no original.
- **Precisão máxima:** usa o modelo de idioma mais preciso do Tesseract e amplia imagens de baixa resolução. É bem mais lenta; use em documentos difíceis.
- **PDF com assinatura digital:** o OCR invalida a assinatura da cópia. Por isso o programa só faz OCR nesses arquivos se você marcar a opção correspondente. O original continua válido.

### Dicas para um OCR melhor
- Escaneie a 300 DPI, em tons de cinza, com a folha reta.
- Fotos de celular: boa iluminação, sem sombra, enquadrando só a folha.
- Texto manuscrito, carimbos sobrepostos e tabelas complexas tendem a ter mais erros.

### Backup e sincronização com o iPhone

Em **Ajustes › Escolher nuvem**, escolha onde guardar os PDFs. O Prumo usa uma pasta "Prumo PDF" dentro da nuvem; o mesmo vale no iPhone (Ajustes › Escolher nuvem).

- **iCloud Drive** (recomendado para quem usa iPhone): instale o iCloud para Windows (Microsoft Store), entre com a conta Apple e ligue o iCloud Drive. No iPhone, escolha o iCloud Drive no Prumo.
- **Google Drive, OneDrive, Dropbox**: funcionam como backup e para sincronizar entre computadores. No iPhone, o Google Drive e o OneDrive não deixam outros apps usarem pastas deles; o Dropbox depende do app dele.
- Favoritos e a ligação com as cópias de OCR vão junto (arquivo oculto `.prumo\library.json`). Se os dois aparelhos mudarem ao mesmo tempo, o Prumo junta as mudanças.

### Envios cifrados com o Got It!

Com o cofre ligado nos dois apps, o Prumo e o Got It! trocam PDFs cifrados (formato em `docs/envelope-color-v1.md`).

1. Uma vez só: em **Ajustes › Cofre › Conectar ao Got It!** no Prumo e em **Ajustes › Segurança › Conectar ao Prumo PDF** no Got It!. Os dois mostram o mesmo código de 24 algarismos; confirme só se for igual.
2. Para mandar: **Compartilhar › Enviar ao Got It! (cifrado)**. O envio fica em `Documentos\Color Software\Envios cifrados` e só o cofre do Got It! conectado abre.
3. Um envio do Got It! (`.prumoenv`) aberto no Prumo entra direto na biblioteca, cifrado, e o arquivo do envio é apagado.

### Esqueci a senha do Prumo

Por segurança, não há como ver a senha. Para desfazer o bloqueio, feche o Prumo, abra o **Prompt de Comando** (menu Iniciar › digite “cmd”) e rode:

```
reg delete "HKCU\Software\Prumo\PrumoPDF" /v app_lock_hash /f
```

Na próxima vez, o Prumo abre sem senha (e dá para criar outra em Ajustes). Os PDFs não são afetados: continuam na pasta da biblioteca. Isso vale só para a senha do app: **a senha de um PDF protegido não tem como ser recuperada**, nem pelo Prumo nem por outro programa.

## 3. Para quem for mexer no código

```
app/            código do aplicativo (Python + PySide6)
  main.py         ponto de entrada (janela, --classico, --ocr-worker, --self-test, --demo)
  app_window.py   janela principal, navegação, avisos e fila de OCR
  screens.py      telas no estilo do iPhone
  ios_theme.py    cores, fontes e ícones; ios_kit.py: cartões, busca, alertas
  reader.py       leitor (modos Página e Texto): miniaturas, seleção, destaques e painel de ferramentas
  reader_select.py barrinha que aparece ao selecionar texto (cores, copiar, tirar destaque, resumo)
  reader_history.py desfazer e refazer no leitor (cópias do arquivo antes e depois de cada mudança)
  reader_text.py  texto das páginas (busca, modo leitor, posições para selecionar)
  signing.py      assinatura digital PAdES (A1 e A3 pelo Windows, com o pyHanko)
  wincert.py      A1 entregue ao Windows (CNG): chave não exportável, TPM quando há, assinatura pelo Windows
  protection.py   Acesso controlado a pastas do Microsoft Defender (proteção contra ransomware)
  winsys.py       programas do Windows pelo caminho completo; busca no PATH sem a pasta atual
  sign_ui.py      telas de assinar e a seção “Assinatura digital” dos Ajustes
  annotations.py  destaques gravados no PDF (anotações /Highlight)
  summary.py      “Adicionar ao resumo” (Nome - resumo.pdf; trechos em .prumo/resumos)
  page_tools.py   cortar, girar e numerar páginas (as contas ficam em pdfops.py)
  page_view.py    página grande por cima da tela (Organizar, Remover, Extrair)
  rubberband.py   retângulo de seleção com o mouse
  library.py      biblioteca (pastas reais + metadados em .prumo/library.json)
  pdfops.py       remover, extrair, incluir, reorganizar, dividir
  services.py     miniaturas, análise em segundo plano, fila de OCR
  machine.py      perfil do computador (núcleos, memória, bateria) e os limites que dependem dele
  core.py         análise de páginas, combinar, extrair
  ocr_worker.py   processo separado que roda o OCR de um arquivo
  ocr_plugin.py   plugin do OCRmyPDF: confiança por página e progresso
  page_*.py       telas antigas (abertas com --classico)
tests/          testes automáticos: python -m unittest discover -s tests
build/          requirements, PyInstaller, Inno Setup e o script de build
tessdata_common/ arquivos de configuração do Tesseract usados pelo app
```

Rodar sem instalar (com o ambiente `.venv` já criado pelo build): `.venv\Scripts\python app\main.py`

Os critérios de classificação de página (quantidade mínima de texto, cobertura por imagem) ficam no início de `app/core.py`.

## 4. Componentes e licenças (todos gratuitos)


| Componente | Uso | Licença |
|---|---|---|
| Tesseract (UB Mannheim) | motor de OCR | Apache 2.0 |
| OCRmyPDF | monta o PDF com a camada de texto | MPL 2.0 |
| pypdfium2 / PDFium | leitura e miniaturas | Apache 2.0 / BSD |
| pikepdf, pypdf | combinar e extrair | MPL 2.0, BSD |
| PySide6 (Qt) | interface | LGPL v3 |
| img2pdf, Pillow | imagens em PDF sem perda de qualidade | LGPL v3, MIT-CMU |
| pillow-heif (libheif) | fotos HEIC do iPhone | BSD-3 (libheif: LGPL v3) |
| mammoth | .docx em PDF sem o Word | BSD-2 |
| fpdf2 | texto, HTML e .docx em PDF com texto selecionável | LGPL v3 |
| UVDoc (Verhoeven, Magne, Sorkine-Hornung, SIGGRAPH Asia 2023) | modelo de correção de páginas curvas (models/uvdoc.onnx, exportado do original) | MIT |
| ONNX Runtime, NumPy | roda o modelo UVDoc no computador | MIT, BSD-3 |
| pyHanko | assinatura digital PAdES | MIT |

O Ghostscript **não** é usado: desde a versão 17, o OCRmyPDF consegue trabalhar sem ele.
