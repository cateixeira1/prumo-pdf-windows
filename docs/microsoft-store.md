# Prumo PDF na Microsoft Store

Desde a versão 1.20.0 o Prumo PDF para Windows é distribuído só pela Microsoft Store. Este arquivo reúne o que
o repositório faz sozinho e o que precisa ser feito à mão no Partner Center.

## O que o GitHub Actions faz a cada montagem

O workflow `windows.yml` monta o aplicativo e roda os testes. Depois, ele:

1. gera o pacote para a Store, `PrumoPDF_<versão>_Store_sem_assinatura.msix`, com a identidade reservada no
   Partner Center (`ColorSoftware.PrumoPDF`, editor `CN=14A65191-FC80-4E0D-8BDB-C2902164E3DC`). Ele sai sem
   assinatura porque a Microsoft assina o pacote ao aceitar o envio;
2. gera um pacote de teste igual, com identidade provisória e certificado próprio, e o instala no Windows do CI;
3. roda a autoconferência dentro do pacote instalado. Ela confere o leitor isolado no AppContainer, o cofre
   (o Argon2id do pacote tem de dar o valor de referência), o Tesseract de dentro do pacote e o item
   "Converter em PDF com o Prumo" registrado no Explorador;
4. guarda os pacotes e o instalador de teste nos artefatos da execução. Para baixar, é preciso estar logado no
   GitHub. Nada vai para a página Releases nem para a branch pública `windows-output`.

O workflow manual `windows-msix.yml` roda, além disso, o Windows App Certification Kit.

## Enviar uma versão (Partner Center)

1. Abra a execução do `windows.yml` na branch `main` (Actions) e baixe o artefato `prumo-pdf-pacotes`.
2. No Partner Center, abra o Prumo PDF, crie um envio e, em **Pacotes**, envie o
   `PrumoPDF_<versão>_Store_sem_assinatura.msix`. Cada envio precisa de um número de versão maior que o anterior
   (o `AppVersion` de `build/PrumoPDF.iss`).
3. Confira a listagem e envie para certificação.

## Primeiro envio: o que só o dono da conta pode preencher

- **Preço e disponibilidade:** gratuito ou pago; mercados.
- **Classificação etária:** o questionário da IARC.
- **Listagem na Store:** descrição, ao menos uma captura de tela (o CI gera capturas em `windows-output/screenshots`)
  e as palavras de busca.
- **Política de privacidade:** pacotes Desktop Bridge (aplicativos de desktop em MSIX) sempre precisam de uma
  (política 10.5.1 da Store). O Partner Center aceita um link ou o texto colado. Há um texto pronto abaixo, para
  revisar.
- **Justificativa da capacidade restrita `runFullTrust`:** o campo aparece em "Opções de envio". Texto sugerido
  abaixo.

### Justificativa sugerida para `runFullTrust`

> Prumo PDF is a desktop (Win32) application packaged with MSIX. It needs runFullTrust to run its own desktop
> process. To process untrusted PDF and image files, it starts a separate reader process inside an AppContainer
> with no capabilities, so file parsing runs isolated from the user's files and from the network. It also runs
> the bundled Tesseract OCR engine and optionally converts Office files with the user's installed Microsoft
> Office. The app does not access the internet.

### Política de privacidade (rascunho para revisar)

> **Política de privacidade do Prumo PDF para Windows**
>
> O Prumo PDF é publicado pela Color Software e funciona inteiramente no seu computador.
>
> **O que o Prumo acessa.** Os arquivos que você abre, importa ou converte (PDFs, imagens e documentos do Office).
> Eles ficam na pasta da biblioteca que você escolher. Se essa pasta estiver numa nuvem (iCloud Drive, OneDrive,
> Google Drive ou Dropbox), quem envia os arquivos para lá é o programa da própria nuvem, conforme a política dele.
>
> **O que o Prumo guarda.** Os ajustes do aplicativo, miniaturas e o texto das páginas para a busca, no seu
> computador. Com o cofre ligado, os PDFs e essas cópias ficam cifrados com uma chave que só a sua senha ou a
> sua chave de recuperação abrem; a Color Software não tem acesso a elas. Certificados digitais A1 importados vão
> para o armazenamento de certificados do Windows.
>
> **O que o Prumo envia.** Nada. O aplicativo não tem conta de usuário, não coleta dados de uso, não mostra
> anúncios e não se conecta à internet. As atualizações chegam pela Microsoft Store.
>
> **Contato.** [e-mail de contato da Color Software]

## Ordem sugerida para a troca

1. Juntar as branches de segurança à `main` só quando o primeiro envio estiver aprovado na Store. A partir da
   1.20.0, a `main` deixa de publicar o instalador na página Releases.
2. Com o Prumo já disponível na Store, apagar a versão `ultima-versao` da página Releases, que ainda oferece o
   instalador antigo, e trocar os links do site para a página da Store.
3. Quem tem a versão antiga instalada recebe, na versão da Store, o aviso para desinstalá-la.
