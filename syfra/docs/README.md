# Documentação do Syfra

[Instalar e abrir o Syfra](operacao/terminal.md#instalar-e-abrir-o-syfra) · [Operação](#operação) · [Arquitetura](#arquitetura) · [Referência](#referência) · [Validação](#validação) · [Exemplos](#exemplos) · [Histórico](#histórico)

Para rever uma campanha com avaliações gravadas, abra **2:research → Actions → Replay → Reproduzir campanha**. Veja [como funciona o replay](arquitetura/strategy-feed.md#replay-de-campanha). Para contribuir, leia o [mapa do código](arquitetura/visao-geral.md#mapa-do-código) e o [padrão documental](#como-manter-a-documentação).

[Licença MIT do Syfra](../LICENSE) · [Redistribuição dos componentes](referencia/redistribuicao.md) · [Preparar uma versão](referencia/redistribuicao.md#preparar-uma-versão) · [Avisos de terceiros](../THIRD_PARTY_NOTICES.md)

## Operação

| Tarefa | Guia |
| --- | --- |
| Instalar a versão nativa do seu sistema | [Linux](operacao/terminal.md#instalar-e-abrir-o-syfra) · [Windows](https://github.com/spectralnull/syfra-release/tree/main/syfra-windows) · [macOS](https://github.com/spectralnull/syfra-release/tree/main/syfra-mac) |
| Navegar entre as mesas, localizar uma janela ou controlar os serviços | [Terminal e atalhos](operacao/terminal.md) · [Ligar, desligar e reiniciar](operacao/terminal.md#ligar-desligar-e-reiniciar-o-syfra) |
| Preparar uma pesquisa e conferir a carteira, o perfil e o recibo | [Console `/pesquisa`](operacao/operar-pesquisa.md) · [Destino](operacao/operar-pesquisa.md#escolher-onde-executar) · [Configuração](operacao/operar-pesquisa.md#instalação-e-configuração) |
| Conferir a política de uma conta ou revisar uma ordem | [Paper e Live](operacao/operar-execucao.md) · [Ordens manuais](operacao/operar-execucao.md#operar-pela-janela-manual-trading) · [Chase](operacao/operar-execucao.md#chase-order) |
| Investigar um sinal sem posição ou conferir o saldo | [Signals](operacao/operar-execucao.md#sinais-das-estratégias) · [Positions e Wallet](operacao/positions-execution-field.md) |
| Acompanhar capital, risco e desempenho | [System](operacao/system.md) · [Movimentações de capital](operacao/system.md#movimentações-de-capital-na-bingx) |
| Investigar um alerta ou configurar notificações | [Logs e diagnóstico](operacao/logs.md) · [Painel indisponível](operacao/logs.md#diagnóstico-do-painel-local) · [Discord](operacao/notificacoes-discord.md) |

**Animações com dados simulados** · [Do Factory ao Monitor](preview/factory.webp) · [Ganhos e perdas na carteira](preview/wallet-impact.webp) · [Aprovação de uma estratégia](preview/strategy-approval.gif)

**Imagens da interface** · [Launcher](preview/launcher.png) · [Market em 1366 × 768](preview/workspace-1366.png) · [Market em 1920 × 1080](preview/workspace-1920.png) · [Health](preview/strategy-health.png) · [Shadow](preview/strategy-shadow.png)

## Arquitetura

- [Visão geral e mapa do código](arquitetura/visao-geral.md) descreve a passagem do pedido pela interface, pontes locais, pesquisa, workers e execução.
- [Factory e Monitor](arquitetura/strategy-feed.md) detalha fontes, [cobertura da campanha](arquitetura/strategy-feed.md#cobertura-da-campanha), controle dos serviços, replay, carteiras e recibos.
- [Strategy Health e Shadow](arquitetura/strategy-health.md) documenta o ciclo de vida das observações, a persistência e os limites da comparação.

## Referência

| Assunto | Contratos e parâmetros |
| --- | --- |
| Entrada de uma estratégia | [Composição pelo catálogo](referencia/composicao-nativa.md) · [Importação de carteiras AlgoMaker](referencia/alg-carteiras.md) |
| Mercado e universo | [Perpétuos de ações, TradFi e cripto](referencia/perpetuos-de-acoes.md) |
| Interface | [Sugestão de padrão para janelas](referencia/padrao-de-janelas.md) · [Barra de título e botões](preview/janela-cabecalho.png) · [Painel da engrenagem](preview/janela-configuracao.png) |
| Pesquisa no Factory | [Sweep V6-A](referencia/sweep-v6.md) · [OCC EMA V1](referencia/occ-ema-v1.md) · [Mineração paramétrica](referencia/mineracao-occ.md) |
| Gestão da posição | [Stop and Reverse](referencia/stop-and-reverse.md) · [Saída por ROI sobre margem inicial](referencia/roi-saidas.md) |
| Robustez | [Provas WhatIf](referencia/whatif.md) |

## Validação

Comece pelo [guia de validação contínua](validacao/validacao-continua.md) e consulte os [comandos de desenvolvimento](validacao/validacao-continua.md#comandos-de-desenvolvimento) e o [modelo de entrega](validacao/validacao-continua.md#modelo-de-entrega). O [registro](../validation/registry.json) liga os arquivos aos componentes e os [exemplos de validação](../validation/examples/) descrevem entradas reproduzíveis. Uma medição vale para as revisões, os dados e o período indicados no relatório.

| O que conferir | Procedimentos e resultados |
| --- | --- |
| Interface e navegação | [Actions e editor](validacao/actions-validacao.md) · [Factory, Monitor e Setup](validacao/factory-validacao.md) · [Flow e Wallet](validacao/flow-wallet-validacao.md) |
| Execução e conciliação | [Paridade do replay BingX](validacao/paridade-bingx.md) · [Saídas por ROI](validacao/roi-validacao.md) · [Cobertura por contrato](validacao/evidencias/roi-cobertura.md) |
| Estratégias e carteira | [Auditoria Sweep em Paper](validacao/sweep-v6-validacao.md) · [Health P1 e Shadow Portfolio](validacao/strategy-health-p1.md) |
| Estudos quantitativos, em ordem de leitura | [2. Inventário e histórico](validacao/validacao-historica.md) → [3. Seleção](validacao/inteligencia-selecao.md) → [3.5. Famílias](validacao/descoberta-familias.md) → [4. Oportunidades](validacao/qualidade-oportunidades.md) |

### Evidências de referência

- **Carteiras AlgoMaker** · [Inventário](validacao/evidencias/alg-inventario.json) · [Pole Position](validacao/evidencias/alg-pole.json) · [Setup individual](validacao/evidencias/alg-individual.json) · [Carteira alternativa](validacao/evidencias/alg-alternativa.json)
- **Mercados e composição** · [Perpétuos de ações](validacao/evidencias/alg-stock-perpetuals.json) · [Replay de composição](validacao/evidencias/composicao-replay.json)
- **Mineração OCC** · [Inventário do motor](validacao/evidencias/occ-mining-motor.json) · [Laboratório](validacao/evidencias/occ-mining-lab.json) · [Replay](validacao/evidencias/occ-mining-replay.json)

## Exemplos

Confira o destino e os parâmetros antes de reutilizar um exemplo. Alguns textos mencionam Live. Nenhum arquivo autoriza ordens.

| Uso | Entrada |
| --- | --- |
| Abrir a prévia de uma pesquisa mista no editor | [Paper Bybit com cripto e ações, 2.000 USDT](exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt) |
| Comparar pedidos de pesquisa | [Sweep V6-A com 200 USDT a 1×](exemplos/pesquisa-sweep-v6a-200-usdt-1x.md) · [Sweep com T8 e T16](exemplos/pesquisa-sweep-v6a-t8-t16-1x.md) |
| Distinguir a configuração de exemplo do perfil do estudo | [Perfil Sweep Paper](exemplos/sweep-v6-paper.json) · [Perfil de validação Paper](exemplos/sweep-v6-validacao-paper.json) |
| Testar composição ou importação | [Regra Supertrend](exemplos/composicao-supertrend.json) · [Carteira alternativa .alg](exemplos/alg-alternativa.alg) |

## Histórico

Estes documentos preservam o contexto de decisões, pedidos de implementação e entregas anteriores. Consulte [Operação](#operação) para os procedimentos em uso.

- **Desenhos iniciais** · [Controle do Factory e Paper](historico/controle-factory-paper.md) · [Pesquisa pelo console](historico/pesquisa-pelo-console.md) · [Sweep com indicadores](historico/mineracao-sweep-indicadores.md)
- **Integrações** · [Migração dos workers](historico/integracao-workers.md) · [Sinais Bybit e execução BingX](historico/execucao-bingx-sinais-bybit.md) · [Do sinal à posição](historico/sinais-e-abertura-de-posicao.md) · [Registro de implantação do ROI](historico/roi-implantacao.md)
- **Pedidos de implementação** · [Histórico BingX no QuantInsight Lite](historico/prompt-quantinsight-lite-bingx.md) · [Stop and Reverse no Syfra](historico/prompt-syfra-stop-and-reverse.md)

## Como manter a documentação

1. Escolha a seção pela pergunta do leitor. Em `operacao/`, explique como agir e conferir o resultado. Em `arquitetura/`, mostre responsabilidades, contratos e dependências. Em `referencia/`, detalhe regras, parâmetros, unidades e limites. Atualize a página existente quando o assunto já tiver uma fonte principal.
2. Separe entradas de resultados. Guarde exemplos públicos em `exemplos/`, imagens em `preview/`, procedimentos e estudos em `validacao/` e resultados sanitizados de referência em `validacao/evidencias/`. Mantenha os relatórios locais em `.state/`. Preserve o conteúdo de anexos identificados por hash. Para material superado, use `historico/` e indique o guia atual.
3. Use nomes em minúsculas com hífens, título único, link de volta à seção deste índice nas páginas de orientação, links relativos ao arquivo e comandos a partir da raiz do Syfra. Identifique dados simulados, retrospectivos ou observados. Para caminhos externos ao repositório, escreva o caminho como código e indique o projeto de origem.
4. Inclua o documento neste índice e revise os consumidores antes de mover um arquivo. Siga a [verificação da documentação](validacao/validacao-continua.md#verificar-a-documentação) e as [instruções do projeto](../AGENTS.md).
