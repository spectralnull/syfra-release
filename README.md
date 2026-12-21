# Syfra

**Pesquise estratégias, reproduza campanhas e acompanhe posições em um único terminal.** Escreva uma hipótese em português, teste no Factory e compare os resultados antes de colocar uma estratégia no Monitor.

O Syfra nasceu no **Linux**. As versões nativas para **Windows** e **macOS** usam o mesmo núcleo de pesquisa e execução. Este repositório reúne os fontes das três plataformas, o worker e o QuantInsight Lite.

[Instalação](docs/instalacao.md) · [Guia do terminal](syfra/docs/operacao/terminal.md) · [Notas de versão](CHANGELOG.md) · [Pacotes publicados](https://github.com/spectralnull/syfra-release/releases)

![Demonstração de uma pesquisa no Factory](syfra/docs/preview/factory.webp)

## Escolha seu sistema

| Sistema | Pacote da versão | Comece por aqui |
| --- | --- | --- |
| Linux | `syfra-linux-*.zip` | [Instalar as dependências e abrir o terminal](docs/instalacao.md#linux) |
| Windows Server x64 | `syfra-windows-x64-*.zip` | [Instalar os serviços Windows](docs/instalacao.md#windows-server-x64) |
| macOS 13 ou superior, Intel e Apple Silicon | `syfra-macos-*.zip` | [Instalar o Syfra.app](docs/instalacao.md#macos) |

O arquivo [VERSION](VERSION) identifica o conjunto. O sufixo `rc` indica uma versão candidata. A verificação no Linux usa simulações. Consulte o [histórico de versões](CHANGELOG.md) antes de atualizar uma instalação em uso.

## Faça uma primeira pesquisa

Abra **Research → Actions → Nova pesquisa**, selecione uma carteira **Paper** e use um [exemplo de pesquisa](syfra/docs/operacao/operar-pesquisa.md). Confira o período, os custos e o destino na prévia. As ordens Paper são simuladas. [Operar em Live](syfra/docs/operacao/operar-execucao.md) exige configuração e autorização separadas. O [guia do console](syfra/docs/operacao/operar-pesquisa.md#instalação-e-configuração) explica os requisitos de agente e motor.

## Para desenvolver

| Diretório | Função |
| --- | --- |
| [syfra](syfra/) | Terminal Linux, interface React, APIs e regras compartilhadas |
| [syfra-windows](syfra-windows/) | Serviços Windows, adaptadores e instalador |
| [syfra-mac](syfra-mac/) | Aplicativo AppKit, WebKit e integração com launchd |
| [zustmme](zustmme/) | Worker do Factory e do Monitor |
| [quantinsight-lite](quantinsight-lite/) | Biblioteca Python de dados e indicadores |

Os cinco diretórios fazem parte deste repositório. Para gerar os pacotes em Linux, siga o [guia de distribuição](docs/distribuicao.md). Para navegar pelo código, consulte a [arquitetura](syfra/docs/arquitetura/visao-geral.md) e o [índice do Syfra](syfra/docs/README.md).

## Licenças

Copyright © 2026 SPECTRALNULL. O código próprio e o código reutilizado com autorização estão sob a [licença MIT](LICENSE). O [indicador Market Structure Shift](quantinsight-lite/src/quantinsight/indicators/market_structure_shift/engine.py) conserva a [MPL-2.0](quantinsight-lite/LICENSES/MPL-2.0.txt). Consulte os [avisos de terceiros](THIRD_PARTY_NOTICES.md). O motor AlgoMaker é obtido separadamente e mantém suas próprias condições.
