# Preparar uma versão do Syfra

[Início](../README.md) · [Instalação](instalacao.md) · [Notas de versão](../CHANGELOG.md) · [Licenças](../syfra/docs/referencia/redistribuicao.md)

## Recompilar o monorepo

Use um checkout Git completo em Linux com Python 3.11 ou superior, Git, Node.js 22.12 ou superior, npm e `sha256sum`. Para os testes do Mac prefira Python 3.11. Se o executável estiver fora do PATH, defina `SYFRA_MAC_PYTHON` com o caminho do interpretador. O build usa `npm ci` e o arquivo oficial Node para Windows fixado em [windows_node.py](../syfra-windows/tools/windows_node.py). Para trabalhar offline, prepare o cache do npm e aponte `SYFRA_NODE_ARCHIVE` para o ZIP correspondente. O empacotador verifica o hash.

Use uma pasta sem alterações pendentes. Execute na raiz do clone.

```bash
./scripts/publish-release.sh --check
./scripts/publish-release.sh
```

O primeiro comando verifica o inventário local. O segundo recompila a versão de [VERSION](../VERSION) em uma cópia temporária. O ZIP de fontes permite estudar o código sem Git. Os builds das plataformas usam o índice e a revisão Git para identificar os arquivos. Para reproduzir uma entrega, use o commit indicado em `release.json`.

## Atualizar a partir dos projetos de desenvolvimento

Mantenha `syfra`, `syfra-mac`, `syfra-windows`, `quantinsight-lite`, `zustmme` e o clone de `syfra-release` como diretórios irmãos. Registre as novidades em `syfra-release/CHANGELOG.md` e salve as alterações de manutenção em um commit local. Quando a versão ainda não tem notas, o comando registra a contagem de arquivos atualizados. Antes de sincronizar, incorpore nas origens eventuais contribuições recebidas nos cinco diretórios públicos.

Na raiz do **Syfra de desenvolvimento**, confira os diffs dos cinco projetos. O exportador usa os arquivos rastreados com as alterações locais, inclusive exclusões. Registre os novos fontes no índice de cada projeto. Os dois comandos abaixo usam uma versão de exemplo.

```bash
./scripts/publish-release.sh --version 0.1.0-rc.1 --check
./scripts/publish-release.sh --version 0.1.0-rc.1
```

Na primeira etapa o exportador confere os caminhos, tipos e padrões de credenciais antes de copiar os arquivos. Os cadastros, as configurações privadas e o runtime anterior ficam de fora. O arquivo local opcional `syfra/.state/syfra-release-deny.txt` permite rejeitar marcadores adicionais, um por linha. A variável `SYFRA_RELEASE_DENY_FILE` pode indicar outro arquivo privado. Nunca versione essa lista.

A sincronização roda em um clone temporário do próprio monorepo. Ela atualiza os cinco diretórios, os links de documentação, as licenças e a versão. Os commits locais de fontes e runtime ficam disponíveis no checkout de distribuição apenas depois que os testes passam e as origens são conferidas novamente. A atualização do branch é por avanço direto. O comando preserva os repositórios de origem e não cria tags, não faz push, não publica no GitHub e não instala serviços.

## Conferir a entrega

Cada preparação gera uma pasta em `dist/v<VERSÃO>/<ID_WINDOWS>/`. Entre nela e execute `sha256sum -c SHA256SUMS`.

| Arquivo | Conteúdo |
| --- | --- |
| `syfra-sources-*.zip` | Monorepo completo da revisão pública, sem histórico Git |
| `syfra-linux-*.zip` | Syfra, QuantInsight Lite e zustmme, com fontes e dependências declaradas |
| `syfra-windows-x64-*.zip` | Pacote nativo do Windows Server com os instaladores e o Node verificado |
| `syfra-macos-*.zip` | Kit do Mac com o runtime compilado e o instalador para o usuário |
| `release.json` | Versão do conjunto, commit, identificação interna do Windows, motor e hashes |
| `SHA256SUMS` | SHA-256 dos quatro pacotes e do manifesto |

A automação testa o núcleo e as adaptações em Linux. Os verificadores conferem os avisos de licença, a presença do fonte MPL-2.0, as entradas de cada manifesto e a igualdade dos arquivos compartilhados. A busca automática cobre os padrões implementados. Revise também o diff, imagens e conteúdo de demonstração antes de uma publicação externa. Acompanhe a [validação contínua](../syfra/docs/validacao/validacao-continua.md) para testes de domínio adicionais.

O [workflow de verificação](../.github/workflows/distribuicao.yml) pode gerar artefatos manualmente. A [verificação nativa do Mac](../.github/workflows/macos.yml) é separada. A primeira instalação no Windows precisa de uma máquina de teste adequada. Os testes não autorizam negociação.

## Falhas e reversão

Se um teste falhar ou as origens mudarem, mantenha o lote anterior, corrija a causa na origem correspondente e repita a preparação. Antes de promover uma versão, guarde o manifesto, os hashes e o conjunto anterior. Para reproduzir a anterior, use seu commit em um checkout separado. Em instalações existentes siga os procedimentos de [Windows](../syfra-windows/deployment/README.md#saúde-e-recuperação) e [macOS](../syfra-mac/README.md). Preserve dados, contas e proteções. Reverter fontes não altera um servidor em produção.
