# Redistribuição dos componentes

[Documentação](../README.md#referência) · Referência

## Quais licenças acompanham o Syfra

| Componente | Condições | Onde conferir no pacote |
| --- | --- | --- |
| Syfra para Linux, Windows e macOS | [MIT](../../LICENSE) da SPECTRALNULL para o código próprio | `LICENSE` na raiz de cada projeto e no kit |
| zustmme | MIT da SPECTRALNULL para o código próprio | `zustmme/LICENSE` e `zustmme/NOTICE.md` |
| QuantInsight Lite | MIT da SPECTRALNULL para o código original e o reutilizado com autorização | `LICENSE` e `NOTICE.md` na pasta da biblioteca |
| Market Structure Shift | [MPL-2.0](https://www.mozilla.org/en-US/MPL/2.0/) para `src/quantinsight/indicators/market_structure_shift/engine.py`, derivado do Pine de @douglas_asm | Fonte do indicador e `LICENSES/MPL-2.0.txt` na pasta da biblioteca |
| Interface, fontes e ícones | Avisos e condições de cada projeto | [Avisos de terceiros](../../THIRD_PARTY_NOTICES.md) e `fonts/LICENSE` |
| AlgoMaker e dados de mercado | Termos próprios dos fornecedores | O instalador obtém o motor separadamente. Preserve as condições de acesso aos dados. |

No Windows as pastas dos componentes ficam em `runtime/` e o Lite usa o nome `quantinsight`. No Mac, abra `runtime.zip` e procure `quantinsight-lite`. O wheel Python identifica a composição com a expressão SPDX `MIT AND MPL-2.0`. O texto de cada licença se aplica aos arquivos identificados acima.

## Origem da revisão de 21 de dezembro de 2026

Na comparação por caminho e identificador de objeto Git entre o Lite `a1fbbbc7b906` e o QuantInsight de origem `6ea3463ffc47`, dos 104 arquivos Python do Lite, 62 eram idênticos, 35 diferiam e 7 eram novos. A contagem inclui testes. A autorização da SPECTRALNULL para esta edição cobre também o código reutilizado sob MIT. A licença do projeto pai permanece independente. O arquivo do indicador já declarava a MPL-2.0 e conserva o aviso e o texto da licença.

O worker foi revisado a partir de `4f0e63a7c980`. O código próprio passa a acompanhar a licença MIT. Verifique separadamente as dependências que o ambiente instala.

## Preparar uma versão

O [syfra-release](https://github.com/spectralnull/syfra-release) reúne os cinco componentes. No Linux, mantenha o clone desse repositório ao lado dos projetos de desenvolvimento. Na raiz do Syfra, execute `./scripts/publish-release.sh --version 0.1.0-rc.1` com a versão desejada. Use `--check` para conferir a seleção dos arquivos sem gerar pacotes.

No ambiente de desenvolvimento, o comando importa o conteúdo atual dos arquivos rastreados, inclusive mudanças locais. Revise os diffs e registre arquivos novos antes de preparar a versão. Contas, configuração particular e histórico Git ficam de fora. No monorepo público, o comando recompila a versão local. Veja os [requisitos e a conferência dos pacotes](https://github.com/spectralnull/syfra-release/blob/main/docs/distribuicao.md). O comando prepara a entrega localmente. Publicar no GitHub e instalar em uma máquina são ações separadas.

## Antes de publicar

1. Gere novamente os pacotes nas revisões que serão publicadas. Confira os nomes, hashes, textos de licença, avisos de autoria e presença do código-fonte do indicador. O verificador do Windows confere os arquivos contra as respectivas árvores de trabalho. No Mac, execute os testes de contrato após o build.
2. Use a distribuição atual. A prévia portátil e os ZIPs históricos precedem estes avisos. Preserve os originais históricos separadamente para recuperação.
3. Confira o conteúdo de cada commit que será exposto, inclusive binários e referências antigas. A remoção no checkout atual preserva as versões anteriores. Para dados sensíveis, siga as [orientações do GitHub](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).
4. Mantenha cadastros, chaves de ativação, serviços de produção e relatórios de instalação fora dos arquivos públicos. Valide o empacotamento com configurações descartáveis. Uma distribuição de código não ativa serviços nem autoriza ordens.
