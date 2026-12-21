# OCC EMA V1 no Syfra, Factory e Paper

[Documentação](../README.md#referência) · Referência

[Pedido](#como-pedir) · [Monitor](#monitor-e-recuperação) · [Reprodução](#reprodução-offline) · [Evidência](#evidência-e-limites) · [Recibo de exemplo](#recibo-de-exemplo-sanitizado)

Para pesquisar configurações e selecionar uma EMA por contrato, consulte [Mineração paramétrica](mineracao-occ.md). A regra de prioridade do primeiro período descrita aqui continua valendo apenas para os perfis sem `mining`.

Entrega local de 13/12/2026. O preset `open_close_cross_ema_15m@1.0.0` pertence à QuantInsight. A OCC SMMA continua independente. A V2 não está disponível. O único destino nesta integração é uma carteira Paper vinculada. Nenhuma conta real, campanha existente ou autorização foi usada no ensaio.

A [política compartilhada Stop and Reverse](stop-and-reverse.md) documenta a versão atual. Os hashes, recibos e contagens no fim desta página preservam a referência OCC anterior à extração da política.

## Como pedir

Selecione uma carteira Paper e envie, por exemplo, o texto abaixo em `/pesquisa`.

> Use OCC EMA Original da QuantInsight com QI_OCC_EMA no AlgoMaker. Teste BTCUSDT e ETHUSDT da Bybit Linear USDT em candles LAST fechados de 15m, EMA 726. Opere LONG e SHORT por cruzamento confirmado, sem piramidagem, TP, SL ou prazo. Use Stop and Reverse. Use 100 USDT por backtest independente e o patrimônio disponível após custos. Reserve 90 dias UTC completos fora da amostra além do aquecimento. Exija PF líquido > 1,20 e drawdown máximo < 10% após taxas, slippage e funding da Bybit. Use 4 núcleos e a carteira Paper selecionada.

O Syfra mostra o perfil antes do envio ao controlador. A resposta `confirmo` inicia a pesquisa Paper com os valores exibidos. Para alterar um perfil já fixado, envie outro pedido. O controlador confere a carteira e a revisão. A seleção Live é incompatível. Não há publicação de sinais OCC na fila Live, política de execução Live ou início automático de executores externos.

Se o pedido ficou em **Regra sem suporte** por excluir opções da V1, use **Reavaliar pedido**. O interpretador reconhece “Não utilize indicadores adicionais, piramidagem, stop loss, take profit ou saída temporal” mesmo com quebra de linha depois da vírgula. A exclusão se limita à lista. Uma instrução como “Sem piramidagem, use TP” continua incompatível. A regressão pode ser conferida com `python3 -B -m unittest research.tests.test_occ_pipeline.OccText`.

| Parâmetro | Valor efetivo se omitido |
| --- | --- |
| Período | 726, inteiro de 1 a 2000, ou lista explícita sem repetições após normalização |
| Mercado | Perpétuos do catálogo Bybit Linear USDT ou contratos selecionados |
| Backtest independente | 100 USDT, patrimônio disponível, 1× |
| Janela | 90 dias UTC completos anteriores ao corte, 96 barras por dia |
| Custos de simulação | 5,5 bps de taxa e 2 bps de slippage por perna, funding histórico por liquidação |
| Filtros | PF líquido estritamente acima de 1,20 e drawdown estritamente abaixo de 10% |
| Factory | 4 processos, conforme capacidade publicada |
| Paper | Mercado, 1×, margem por vaga, uma vaga, spread máximo de 15 bps na entrada, 30 s de validade |

As taxas são premissas do ensaio, sem consulta à tabela pessoal da corretora. A carteira tem saldo próprio. O capital inicial de cada backtest não altera esse saldo.

## Origem do resultado

1. `research/interpreter.py`, `research/occ.py` e `research/service.py` usam o manifesto de `zustmme/research_profile.py`. O registro da pesquisa fixa o período UTC, perfil, carteira e modelo compilado. O hash considera as dependências e os caminhos importados, inclusive fontes locais sem commit. Mudança de caminho pode exigir nova pesquisa. O recibo local mostra a procedência. A consulta de descoberta do interpretador omite esses caminhos.
2. `zustmme/occ_signal.py` registra o indicador por processo, constrói `IndicatorDecl` e chama `compute_indicators`. QuantInsight calcula as EMAs, a prontidão, os cruzamentos e as intenções. O worker compara relógio, validade e pulso de cada barra e os IDs canônicos com `SignalReplay`. Usa `value` apenas com `valid=1`. Estado direcional persistente não dispara operações. Registro ausente, colisão ou divergência bloqueia a pontuação.
3. `factory/occ_research.py` enumera os pares contrato/período. O Generator não participa. Para uma lista como `EMA 726, 1200 e 726`, os períodos únicos são 726 e 1200. Ambos recebem o mesmo prefixo, calculado pelo registro para o maior período. A primeira opção é a única elegível para Paper, mesmo se outra opção tiver PF maior. Não há seleção de vencedor em OOS nem promoção da segunda opção se a primeira falhar.
4. Cada contrato precisa de 5N barras anteriores ao corte inicial. Com N=726 são 3.630 + 8.640 = 12.270. Com N=1200 são 6.000 + 8.640 = 14.640. O worker pagina em lotes de até 1.000 candles. Falta de histórico não desloca o corte. Os arquivos da campanha incluem catálogo datado, páginas recebidas em `public_data`, tentativas em `results`, hashes de LAST, MARK e funding, e livros em `evidence`. A coorte vem do catálogo ao final do período e o histórico REST é reconciliado. Não comprova a informação disponível em tempo real em cada decisão passada.
5. O simulador `factory/stop_and_reverse.py` usa `position_policy.decide` e recebe pulsos assinados e IDs. Inicia zerada, executa na abertura LAST seguinte e ignora pulso do lado atual. Sinal sem abertura posterior fica registrado. No mesmo instante, primeiro liquida funding sobre a exposição anterior usando MARK de abertura, depois fecha o saldo e recalcula o lote da nova entrada com o caixa após custos. Cada perna incorpora slippage e arredondamento desfavorável ao tick. A taxa incide sobre o notional preenchido. O slippage informado já está nos preços. Uma reabertura abaixo de mínimo ou sem saldo deixa a carteira zerada e registra o motivo.
6. `factory/ledger.campaign_screen` usa P&L líquido das operações encerradas, incluindo funding atribuído, e a curva desde o capital inicial com marcação no fechamento MARK. A comparação usa frações antes da apresentação decimal. Sem perdas não há PF finito para aprovação. O saldo aberto fica marcado, sem encerramento artificial no fim da série. O realizado informado corresponde à variação de caixa, incluindo taxa inicial e funding da posição ainda aberta. O não realizado corresponde à variação de preço remanescente. Não há simulação de liquidação, fila de ordens ou impacto por profundidade.

## Monitor e recuperação

O Monitor confere o contrato, listagem, parâmetros, hashes, modelo e filtro OOS. `monitor/occ_market.py` lê o prefixo arquivado e os candles fechados observados, verifica continuidade e reconstitui `SignalReplay` silenciosamente com `history_only=True` até o cursor. A inscrição não entra retroativamente. Em lacuna recuperada, registra todos os pulsos em ordem, marca os superados e reconcilia o último sinal aplicável. A V1 não tem checkpoint de EMA. O estado durável contém o cursor e a intenção em curso, separados por carteira, campanha e estratégia.

A política `monitor/stop_and_reverse.py` grava a decisão antes de atuar. Cada perna é identificada por carteira, campanha, estratégia, símbolo, evento e ação. A saída reduz somente a posição própria, permanece válida para redução de risco mesmo com a admissão pausada e aguarda cotação observável posterior à decisão. Ordens pendentes, saída incerta ou parcial impedem abertura. O fechamento e o registro da perna são atômicos no SQLite. A segunda transação relê o estado e verifica novamente o destino, admissão, capital, funding, spread, limites e lote. A entrada expira no menor prazo entre a janela configurada e o próximo fechamento de 15m. O preço Paper usa o bid ou ask observado, com slippage, sem retroagir à abertura histórica. Não há garantia de preço comum entre as pernas.

Para identificar regressões, confira a cada fechamento e após reinício os horários UTC de confirmação, recebimento, decisão, expiração e execução, a continuidade do cursor, os IDs, as quantidades e o lado desejado e efetivo. A atividade Paper mostra decisões, motivos, pernas e ordens. Investigue a primeira divergência de pulso, duplicata, redução sem confirmação, exposição inesperada ou lançamento de funding repetido. Uma nova entrada requer autorização de admissão vigente e intenção válida. Uma carteira inativa com posição permanece sob gestão para saída, sem autorização de reentrada.

## Reprodução offline

> Para uma nova execução, [confirme a origem do QuantInsight Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Os resultados registrados abaixo pertencem ao ambiente original. Uma troca de motor ou revisão pode alterar os hashes. Confira a proveniência antes de comparar os resultados.

Referências usadas em conjunto com os arquivos locais da entrega.

| Projeto | Revisão |
| --- | --- |
| Syfra | `105c84c321e4ff86fda490c7beff70a859f2b003` |
| zustmme | `9540e49b3407f5d62dd727dbc7893b68e35917cc` |
| QuantInsight | `0ddacc65c3afd4d20237449a5e040ed17a28e5b1` com OCC EMA V1 local |

O Python do motor isolado inicialmente falhou na importação de `plotly`. O launcher do worker usa as dependências de `QI_EXTRA_PACKAGES`, verifica Plotly e a versão do motor, e fornece o modo offline `occ-example`. Nesta máquina o diretório padrão vem do ambiente virtual do OMEX. O kit instala `ops/requirements-occ.txt` junto da QuantInsight no próprio ambiente e verifica o registro antes do uso. Não foi modificado o pacote proprietário do AlgoMaker. Uma chamada avulsa ao Python local precisa do mesmo ambiente do launcher.

Na raiz do Syfra, os comandos abaixo usam somente testes sintéticos e diretórios temporários. Ajuste os caminhos das instalações se necessário.

```bash
export SYFRA_STRATEGY_RUNTIME_DIR="$(realpath ../zustmme)"
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export ALGOMAKER_PYTHON="$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python"
export QI_EXTRA_PACKAGES="$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
../zustmme/ops/start-worker.sh occ-example
python3 -B -m unittest research.tests.test_occ_pipeline research.tests.test_sma_pipeline
(
  cd "$SYFRA_STRATEGY_RUNTIME_DIR"
  for role in factory monitor ops; do
    PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD/$role:$PWD:$QI_EXTRA_PACKAGES" \
      "$ALGOMAKER_PYTHON" -B -m unittest discover -s "$role"
  done
  PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$QI_EXTRA_PACKAGES" \
    "$ALGOMAKER_PYTHON" -B -m unittest discover -s .
)
npm run typecheck
npm test
npm run validate -- plan --base HEAD
npm run validate:matrix
work="$(mktemp -d)"
python3 -B packaging/macos/build_zip.py --output "$work/syfra.zip"
python3 -B packaging/macos/build_zip.py --verify "$work/syfra.zip"
python3 -B -m validation run --fresh --base HEAD --archive "$work/syfra.zip" \
  --reference-report 0ccf445dbaa911b0aa4b58caa2e41f584e25ade86d92ddfa71d10072ff2be4b2
```

O identificador de referência exige o histórico de validação desta instalação. Em outra instalação, produza o inventário da referência efetiva antes da comparação. Os testes do gateway e do MCP simulado precisam de sockets de loopback. O registro executa `OccText` e o ciclo isolado `position-policy`. O teste direto também separa Factory e Monitor em processos Python.

## Evidência e limites

A fixture oficial com N=3, 1.000 USDT, taxa de 0,001 e slippage zero reproduziu os cinco fills da QuantInsight por ID de gatilho, horário, lado, preço, quantidade e taxa. Tolerância de dez casas decimais para quantidade e taxa. No diagnóstico separado, com custos zerados nos dois livros, a segunda entrada nativa do AlgoMaker 0.0.219 diverge às 04:45 UTC. Esse livro não participa da decisão.

| UTC de 01/01/2026 | Factory | AlgoMaker nativo no diagnóstico |
| --- | --- | --- |
| 04:00 | Abre LONG | Abre LONG |
| 04:45 | Fecha LONG e abre SHORT | Falta a entrada SHORT |
| 05:00 | Fecha SHORT e abre LONG | Abre LONG |

O ensaio integrado usa tradução MCP gravada, chamadas reais ao compilador e avaliador do motor, páginas Bybit sintéticas, relógio fixo e carteira temporária. A janela de 03/10/2025 até 01/01/2026 exclusivo tem 8.640 barras de teste e 3.630 anteriores. A fixture deliberadamente aprova uma candidata e, com o mesmo histórico e PF exigido acima de 999, reprova e publica zero aprovadas. São duas operações fechadas e uma aberta. O funding líquido nessa amostra é zero. Um teste separado cobra funding não nulo na reversão. A verificação inclui falta do adaptador, lacuna de dados, igualdade, pulso repetido, falta de abertura seguinte, fechamento parcial simulado, interrupção após fechamento, retomada, expiração e pausa. Não houve publicação Live.

A ampliação do motor de brackets da QuantInsight mudou a impressão digital da SMA. A comparação da fixture SMA entre a revisão original e os fontes atuais produziu operações e métricas idênticas com taxa/slippage de 0/0 e 4/7 bps. A compatibilidade foi restrita aos hashes revisados de nominal fixo. A rota de despacho OCC mudou o hash de `run_symbol` sem alterar o ramo Sweep. O teste que altera a contabilidade continua rejeitando o recibo antigo.

### Relatórios locais

- `npm run typecheck` passou. `npm test` passou com 70 testes de validação, 393 do frontend e 7 do gateway. Os testes do gateway usaram loopback.
- O worker passou em 64 testes do Factory, 72 do Monitor, 24 de controle e 29 da raiz. Incluem Sweep V5 e V6-A, MSS, SMA e carteiras. Os grupos de pesquisa, campanhas, configuração e isolamento de contas passaram em 113 casos, incluindo 14 do serviço repetidos com permissão de loopback.
- O ensaio do Syfra passou nos três testes OCC e na integração SMA. Os três testes OCC também passaram com os fontes extraídos do ZIP no Python Linux local. Não houve instalação em VM macOS.
- O ZIP local tem 677 arquivos e SHA-256 `d401c8e37b83f28e1bd44af2393733bc5836eec7493e836fea412b601a47da62`. A verificação de distribuição comparou o manifesto com os bytes finais de Syfra, worker, QuantInsight e wheel. A matriz demonstrou 19/19 contratos. Índice local `eaee50de071a8b80132d17facb0368c8d98b97fd8624252e0e66063136875975`.
- Relatório sanitizado de código e distribuição em `.state/validation/v1/7d1dd09a203148efabd6943f378841388565b9a2d89baca745c9f331451f9da9.json`. As verificações técnicas passaram com 529 casos além de integridade e distribuição. Os conjuntos se sobrepõem. O código de saída 2 indica avaliação quantitativa pendente. Faltam pares de versões efetivas para seleção, cobertura nativa e triagem, além das observações operacionais de preservação. Este documento foi acrescentado após a coleta.

### Limites e reversão

A evidência confirma comportamento técnico em simulação. Não estima vantagem econômica, custo pessoal real, retorno fora da amostra em mercados reais ou confiabilidade contínua. Não houve tradução por um modelo remoto, verificação de licença de mineração/distribuição, validação de liquidez em escala, instalação do kit, reinício ou habilitação Live. O motor instalado foi usado para registro, avaliação e diagnóstico. Antes de cogitar execução real, é preciso validar separadamente cada destino, rejeições, parciais, reconciliação após desconexões e controles de exposição, além de obter autorização expressa.

Para recuar, suspenda novas admissões da campanha pelo controle de Monitor sob decisão do operador. Preserve o worker compatível que gerencia posições existentes, o SQLite de cada carteira, recibos, catálogos, capturas, livros, ordens e proteções. Concilie qualquer perna pendente antes da troca. Só então retire o preset do manifesto e retorne os fontes dos componentes afetados às respectivas referências, preservando as versões necessárias para replay. Não reutilize o mesmo identificador de campanha para outro modelo.

## Recibo de exemplo sanitizado

Extração do perfil e do modelo usados no ensaio de dois workers com BTCUSDT sintético. As propriedades de conta e os identificadores aleatórios de execução foram omitidos. Os caminhos usam `$HOME`. O hash corresponde aos caminhos originais. `livePolicyVersion` é um campo de compatibilidade do manifesto comum. O destino é exclusivamente Paper.

<details>
<summary>Perfil, proveniência, hashes das séries, resultado e divergência nativa</summary>

```json
{
  "fixture": "synthetic · research.tests.test_occ_pipeline",
  "compiled": {
    "intent": "start_research_and_paper",
    "preset": "open_close_cross_ema_15m@1.0.0",
    "venue": "bybit_linear",
    "symbolUniverse": "selected_crypto_usdt_perpetuals",
    "initialCapitalUsdt": 100,
    "minProfitFactorExclusive": 1.2,
    "maxDrawdownPctInclusive": 10,
    "oosDays": 90,
    "entryWindowSeconds": 30,
    "factoryCpuCores": 2,
    "livePolicyVersion": 2,
    "paperExecution": {
      "entryMode": "market",
      "exitMode": "market",
      "leverage": 1,
      "positionSizing": "margin_per_slot",
      "maxSpreadBps": 15
    },
    "maxPositions": 1,
    "drawdownComparison": "lt",
    "timeframe": "15m",
    "exitMode": "stop_and_reverse",
    "strategyParameters": {
      "ema_period": 726
    },
    "feeBps": 5.5,
    "slippageBps": 2,
    "symbols": [
      "BTCUSDT"
    ],
    "backtestSizing": "available_equity"
  },
  "model": {
    "engine": "AlgoMaker",
    "version": "0.0.219",
    "signals": "QuantInsight",
    "ruleHash": "19901a2631d1052d547e745db61f855cda7f160f1898d9cab7fa9edfaa429891",
    "modelsHash": "3eb54909f193e567ac17c9032903b3c127e648d950661bfd5bce26a21848b7ac",
    "provenance": {
      "signalEngine": "AlgoMaker.compute_indicators",
      "indicator": "QI_OCC_EMA",
      "grid": "worker.explicit_periods",
      "periods": [
        726
      ],
      "selection": "first_requested_period_only",
      "simulator": "Factory",
      "accounting": "stop_and_reverse@1.0.0",
      "metrics": "Factory.ledger.campaign_screen",
      "warmupBars": 3630,
      "dependencies": {
        "mm-engine": "0.0.219",
        "plotly": "7.1.0",
        "numpy": "2.4.6",
        "pandas": "3.1.1",
        "pydantic": "2.10.6",
        "python": "3.11.18",
        "quantinsight": "0.1.0"
      },
      "sources": {
        "quantinsight.strategies.foundation": "21b4ea6264130eb5a6f92c0ffb893147420679f3c34c089a21bed0085889dc87",
        "quantinsight.strategies.open_close_cross_ema": "90b51a3bed4ef2b19925b2adf111059c9aa0a95d3c333e468ffd336c070c2d96",
        "quantinsight.strategies.open_close_cross_ema.adapter": "09bf5a02ec171f427d7ed5abd47b74dc6ed443a0222df383b4f4b86ebe38432f",
        "quantinsight.strategies.open_close_cross_ema.algomaker": "dbabed52c6ff4ce9feed3d2066deae4e1584b0d879014efffa63a910866f71f6",
        "quantinsight.strategies.open_close_cross_ema.engine": "83db31ba0dde30ed3a9a3efc97a90bfe939c18365039cad596924bfdd10a1b5d",
        "occ_signal": "dc7b6192f18988b02c8ddc533f8a680e465162664392dd80a7d0016cf0815971",
        "mm_engine": "a571b4a77157a2c978b2023b50998c120698ccfa05cfa135768f1e957adbbcc3",
        "mm_engine.strategy.evaluator": "a59c413683dc3477e1296a1a75d3ec3ac1b852be89fb4a1a7601d0679b57be3f",
        "numpy": "92a46f791e453926d3292af2582b89995a289475f0eaaea71a949823200b838a",
        "pandas": "4fb657130d16ec5a1d67f5388862dcdfa38a5cff8191e8d2140f0d5e0dc80f5b",
        "plotly": "151d4d338c4a5f3ee4ba84e723cc8f0d47c2404e8fe2e6089ac3ea1a4735f85b",
        "quantinsight": "4d7ee95dcdd8c704a749acefd96750eee13abfffbb66375193949b2f8fa36d6c",
        "quantinsight.structure_flow.bybit_factory": "800228c599c36d6e78178cf2381b6b03b1962a0f163a6f28c07af8eca8b3c3c1",
        "ledger": "a2fad5709a25361cb92868e1a54433a6029a2d7001ae3ca6eff8639ac3db049e",
        "factory.stop_and_reverse": "096213d98db9a01f98db5412054d411bfe25291f1e3413dce68e75d806738cda",
        "factory.occ_research": "203e73bdad5a2f029eecb2e1cd9a1652366e54cd1f25fa9a03bbe598cafb84e2",
        "research_profile.py": "895e780e3839a64d1a6c263e8e49855cc1f5dc78895fe10761cb71e51f6d90d0",
        "factory/campaign.py": "4a81b91fee94a0ca642ae5bd0af53a0ae098529ba46cbda00152a73c28d4cd14",
        "factory/market.py": "00ce9777b96f4ea1fd03054c202e286086d6c93d0d6d779a112b31f4afd5e935",
        "factory/prepare_research.py": "fabddcb9f55a04c0f561bd1befab8aa5dec75b1736960d2d619ee7b43a01d188",
        "ops/control_state.py": "6534cbf1100c7276d67f9e062796887518d43b94113c63fcf87f85447c9d7501",
        "monitor/market.py": "f2da677e9c3973215f3861e15079e27dd1ecf9bf964f5dd2f2a4484ac6f4a5be",
        "monitor/sma_market.py": "cc9dbcc430f3dad169e0e82322cfb33dbe08620c3c7d2645d05c459b851b1458",
        "monitor/mss_market.py": "ded05296a686aa4b532621bd07db7ac6175dd89c051f1b9f968139062a0868df",
        "monitor/occ_market.py": "163535a000c5652fe32d311f5e08cf063e71455e0a704d386f64ac30af657ae1",
        "monitor/stop_and_reverse.py": "c5bad85457ea2f7a78c80a6f925b0592412a5820fd9e8becc19195e7f84be768",
        "monitor/paper.py": "90964615f91a8975bdd724f18a65d6a105dfc1aa1351ee1d2c179f2dbea95358",
        "monitor/paper_orders.py": "3525adc1c01cf6b6b4ef3e58cb26056b2940be8b25c4847874c34690834b56f0",
        "quantinsight.project": "9a09b64771077be650a798b11cdc644a6ebd56c26ce02d8f50fcb64c7e556085"
      },
      "paths": {
        "mm_engine": "$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/lib/python3.11/site-packages/mm_engine/__init__.pyc",
        "mm_engine.strategy.evaluator": "$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/lib/python3.11/site-packages/mm_engine/strategy/evaluator.pyc",
        "numpy": "$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages/numpy/__init__.py",
        "pandas": "$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages/pandas/__init__.py",
        "plotly": "$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages/plotly/__init__.py",
        "quantinsight": "$HOME/Projects/quantum/quantinsight/src/quantinsight/__init__.py",
        "quantinsight.structure_flow.bybit_factory": "$HOME/Projects/quantum/quantinsight/src/quantinsight/structure_flow/bybit_factory.py",
        "ledger": "$HOME/Projects/SPECTRALNULL/zustmme/factory/ledger.py",
        "factory.stop_and_reverse": "$HOME/Projects/SPECTRALNULL/zustmme/factory/stop_and_reverse.py",
        "factory.occ_research": "$HOME/Projects/SPECTRALNULL/zustmme/factory/occ_research.py",
        "research_profile.py": "$HOME/Projects/SPECTRALNULL/zustmme/research_profile.py",
        "factory/campaign.py": "$HOME/Projects/SPECTRALNULL/zustmme/factory/campaign.py",
        "factory/market.py": "$HOME/Projects/SPECTRALNULL/zustmme/factory/market.py",
        "factory/prepare_research.py": "$HOME/Projects/SPECTRALNULL/zustmme/factory/prepare_research.py",
        "ops/control_state.py": "$HOME/Projects/SPECTRALNULL/zustmme/ops/control_state.py",
        "monitor/market.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/market.py",
        "monitor/sma_market.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/sma_market.py",
        "monitor/mss_market.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/mss_market.py",
        "monitor/occ_market.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/occ_market.py",
        "monitor/stop_and_reverse.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/stop_and_reverse.py",
        "monitor/paper.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/paper.py",
        "monitor/paper_orders.py": "$HOME/Projects/SPECTRALNULL/zustmme/monitor/paper_orders.py",
        "quantinsight.project": "$HOME/Projects/quantum/quantinsight/pyproject.toml"
      }
    }
  },
  "coverage": {
    "warmup_bars": 3630,
    "oos_bars": 8640
  },
  "oosStart": "2025-10-03T00:00:00+00:00",
  "oosEndExclusive": "2026-01-01T00:00:00+00:00",
  "result": {
    "strategy_id": "BTCUSDT:occ_ema_v1_0_0_n726",
    "symbol": "BTCUSDT",
    "outcome": "PASS",
    "profit_factor": "3.328613918797876681221078391",
    "max_drawdown_pct": "1.923850268195809575482793538",
    "trades": 2,
    "final_equity": "102.6121360823500",
    "open_position": {
      "entry_ms": "1767223800000",
      "entry": "105.021",
      "qty": "0.97725",
      "fee": "0.0564474747375",
      "funding": "0",
      "event_id": "open_close_cross_ema_15m:1.0.0:d16fcf0c780bbea5cb85bcd0a3a82178"
    },
    "realized_net_usdt": "2.6326583323500",
    "unrealized_usdt": "-0.02052225",
    "fees_usdt": "0.2833001176500",
    "slippage_usdt": "0.10341380",
    "net_funding_usdt": "0",
    "series_sha256": {
      "last": "16abacfe51d887f0b35d935bc5c55d9825b1184c76bf8f3506544d466ea9d164",
      "mark": "cbe5dd957b31a670f51ee8208169b6ea303ce31ca404398b4d47b778691de7f6",
      "funding": "1e3a82dfb48d2efe98aa00a3de55d3c1f323ffd99da3c1e79cc0e36ff595de17"
    },
    "net_gains_usdt": "3.8439154495875",
    "net_losses_usdt": "1.1548096425",
    "max_drawdown_fraction": [
      99815000000,
      5188293582411
    ]
  },
  "paperWalletId": "00-paper-wallet",
  "live": false,
  "diagnostic": {
    "engine": "0.0.219",
    "fees_and_slippage": 0,
    "quantinsight_entries": [
      [
        "2026-01-01T04:00:00+00:00",
        "long"
      ],
      [
        "2026-01-01T04:45:00+00:00",
        "short"
      ],
      [
        "2026-01-01T05:00:00+00:00",
        "long"
      ]
    ],
    "native_entries": [
      [
        "2026-01-01T04:00:00+00:00",
        "long"
      ],
      [
        "2026-01-01T05:00:00+00:00",
        "long"
      ]
    ],
    "first_different_entry": 2
  }
}
```

</details>
