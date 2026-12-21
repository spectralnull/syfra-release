# Evidência técnica do ROI sobre margem inicial

[Documentação](../README.md#validação) · Validação

Execução offline de 17/12/2026. Hipótese técnica definida pelo pedido do operador. Um alvo deve depender apenas do preenchimento e da base da posição. Se o alvo não for atingido, o T8 deve preservar o livro temporal sobre os mesmos dados. O protocolo fixa 15% no T8, preserva T16 e compara T8 adicionalmente com o T8 original. Não houve busca de parâmetros, otimização ou limiar de vantagem econômica. A janela já arquivada serve à verificação de implementação. Uma inferência sobre retorno futuro exigiria um período intocado.

## Dados e custos

- Catálogo público armazenado, 510 contratos Bybit Linear USDT na fotografia `b64c0c2f101ff7a5a6129942162ca806c3b8f8a1a33af1e8d7134d4ea32fdbfe`. A janela cobre os 180 dias UTC completos de 17/06/2026 até 13/12/2026 inclusive. Fim exclusivo em 14/12/2026 às 00h UTC. Essa é a data da captura, anterior à validação. O catálogo não reconstitui todos os ativos já deslistados.
- LAST de 15 min, MARK e funding arquivados. Sem livro histórico e sem série de execução de 1 min na captura. A execução usa dois ticks de spread modelado, 2 bps de slippage e taxa de 5,5 bps por lado com lote, tick e mínimos. Liquidez suficiente é uma hipótese do modelo. Falta de dados não prova ausência de sinais.
- V6-A da QuantInsight, modelo AlgoMaker 0.0.219. O laboratório recupera decisões arquivadas verificando os hashes da captura e reaplica a avaliação e os filtros. Em BTCUSDT uma regeneração adicional em pasta temporária com rede bloqueada e resposta vazia de minutos reproduziu os 182 eventos registrados por abertura, lado e decisão V6-A em 35,61 s. Os demais contratos usam os registros, sem regeneração integral do indicador. Dados reconciliados não comprovam disponibilidade em tempo real.
- Cada teste começa com 200 USDT, usa `available_equity` a 1× e reinveste o patrimônio disponível. O Monitor foi ensaiado separadamente em carteira sintética com 200 USDT, cinco vagas, máximo de 40 USDT, rejeição da sexta entrada e reutilização após lucro. A comparação por contrato não equivale ao retorno de uma única carteira com cinco vagas. Nenhuma conta foi criada ou reconfigurada.
- PF líquido > 1,20, drawdown < 10%, pelo menos 20 operações e WhatIf eliminatório após retirar a melhor operação com PF > 1,15. Exclusões de duas e três são informativas. Regra `5618d7095ef01eb82a2a5334a3b332d53dbda4660addcccba94ab3c7233675f0`, modelo `fd6f6229183ffd2ead9e9fa7fcbde6361a06da29e2dc11015a88821bcdfdb30d`, saída `459f70756d352bd9afb3d4a4dcf182b488170ee36f2b6bb6d7b64cb13fcce09b`.

## Resultados reproduzíveis

A [tabela por ativo](evidencias/roi-cobertura.md) preserva os contratos sem insumos. Dos 510, faltaram pares de insumos em 13, outros 16 começaram depois do início da janela e 4 tiveram livro incompleto. A comparação abaixo usa somente os 477 contratos restantes, com 12.994 sinais candidatos no total.

| Modalidade | Operações encerradas | TP modelado | Tempo | Aprovadas | Reprovadas | Amostra insuficiente |
|---|---:|---:|---:|---:|---:|---:|
| T8 com TP de 15% | 12.793 | 34 | 12.759 | 35 | 371 | 71 |
| T16 temporal | 12.493 | 0 | 12.493 | 30 | 365 | 82 |

As 65 aprovações abrangem 55 contratos distintos. Em 448 contratos da comparação o T8 preservou entradas, saídas e líquido do controle operação por operação. Nos outros 29 o alvo antecipou pelo menos uma saída. Em relação ao T8 temporal, o líquido fechado foi maior em 17 e menor em 12. As decisões de aprovação coincidiram nos 29, com cinco aprovados, 19 reprovados e cinco sem amostra. Não atribuir a diferença entre T8 e T16 somente ao TP.

Nos 497 replays incluindo janelas parciais foram 13.381 sinais, 37 saídas T8 por alvo e 13.022 por tempo. As 954 provas WhatIf das duas modalidades com livro completo preservaram a sequência de remoções 1, 2 e 3. Os 37 toques intrabar foram ambíguos, sem execução comprovada. As 465 comparações de paridade sem alvo coincidiram. A 1× o objetivo de 15% exige aproximadamente 15% de movimento favorável. É uma configuração distinta da equivalência de distância para alavancagens maiores. A contagem de aprovações não demonstra vantagem econômica. Há múltiplos testes, dependência entre ativos, poucos toques e nenhuma análise de estabilidade fora dessa captura ou de sensibilidade dos resultados a outros custos.

## Reprodução e diagnóstico

> Para uma nova execução, [confirme a origem do QuantInsight Lite](./validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Os resultados registrados abaixo pertencem ao ambiente original. Uma troca de motor ou revisão pode alterar os hashes. Confira a proveniência antes de comparar os resultados.

Usar o checkout Linux com o worker da mesma entrega e o Python licenciado do motor. Definir `CAPTURA` para a pasta offline da campanha contendo `catalog.json.gz`, `public_data/<símbolo>.json.gz` e `evidence/<símbolo>.json.gz`. Não incluir carteira, credenciais ou estado operacional na cópia. O laboratório lê somente os arquivos de insumos indicados. A versão da captura e os hashes por instrumento devem coincidir. Não se distribuem capturas privadas no ZIP.

```bash
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
npm run validate -- plan --base HEAD
npm run validate:matrix
npm test
export ALGOMAKER_PYTHON="${ALGOMAKER_PYTHON:-$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python}"
export QI_EXTRA_PACKAGES="${QI_EXTRA_PACKAGES:-$(realpath ../../OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages)}"
export TMPDIR="$(mktemp -d)"
export SYFRA_STRATEGY_RUNTIME_DIR="$(realpath ../zustmme)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$SYFRA_STRATEGY_RUNTIME_DIR:$SYFRA_STRATEGY_RUNTIME_DIR/factory:$SYFRA_STRATEGY_RUNTIME_DIR/monitor:$QI_EXTRA_PACKAGES"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
"$ALGOMAKER_PYTHON" -B -m unittest research.tests.test_roi_policy execution.tests.test_roi_protection
"$ALGOMAKER_PYTHON" -B -m unittest discover -s research/tests
"$ALGOMAKER_PYTHON" -B -m unittest discover -s execution/tests
"$ALGOMAKER_PYTHON" -B -m validation.roi_lab "$CAPTURA" > "$TMPDIR/replay.json"
```

O perfil reprodutível fica em `research/tests/test_roi_policy.py::fixture`. O parâmetro `--limit 1` reduz o ensaio a um símbolo. O laboratório guarda modelo, configuração, cobertura, decisão e provas WhatIf por modalidade. Comparar `rows`, excluindo duração da medição. Para repetir o controle dos 29, aplicar `factory.paper_replay.simulate_paper` com `hold=8` e os mesmos argumentos da função `temporal` de `validation/roi_lab.py`, seguido de `factory.v6_report.metrics`. Somar `net_usdt` dos registros fechados. O SHA-256 do relatório bruto local com o relógio desta execução foi `0c17a25f0d15ebc98c4a7b73120f97b79c63dcafd1ac1963e31f460a57392b4b`. A tabela sanitizada correspondente tem SHA-256 `91f2961ca3969ce1c33308a1aca51a26d1d86ff39ce0418d96a71d0aae5d69c5`.

O replay dos 510 símbolos do catálogo levou 453,534 s no ambiente local, incluindo leitura dos arquivos, T8, T16 e comparação de paridade. Medição independente de 10.000 cálculos alternando LONG e SHORT com termos já resolvidos, P=100, quantidade=4, alavancagem=10, tick=0,01 e margem=40, usando `time.perf_counter_ns` ao redor de `exit_policy.target`. Mediana de 38,263 µs e p95 de 51,648 µs. Os tempos variam com CPU e carga. Não incluem rede e não definem SLA.

Os 27 casos da suíte `margin-roi` verificam preço, multiplicador, arredondamento, texto, revisão, simulação de minuto, tempo, gap, custos, referência externa, isolamento, reabertura do SQLite, falha de comunicação, cancelamento, redução parcial, alteração externa, ausência de duplicação e transportes. Os testes de interface incluem substituição e remoção do bloco de ROI. Para investigar regressões compare primeiro o hash da política, depois a entrada preenchida, a base de margem, o alvo em ticks, o gatilho, a execução, os custos, o saldo e enfim WhatIf. A [matriz de capacidades](../referencia/roi-saidas.md) e o [registro histórico de implantação e reversão](../historico/roi-implantacao.md) delimitam as provas que ainda faltam.


## Regressão de roteamento no pedido de pesquisa

Na referência local anterior `20261217174045-99fa98d540dc`, o título “Saída por ROI do Syfra” podia bloquear o pedido no destino após a validação do perfil. A margem inicial do TP também podia causar uma pergunta sobre dimensionamento e o MCP não identificava a prévia sem WhatIf. O teste abaixo usa contas descartáveis, relógio do pedido, manifesto e compilador locais, sem despacho financeiro.

```bash
"$ALGOMAKER_PYTHON" -B -m unittest research.tests.test_roi_policy.Factory.test_roi_editor_reaches_bingx_preview_after_retry research.tests.test_roi_policy.Factory.test_roi_preview_keeps_each_destination_and_refuses_extra_protection research.tests.test_sizing_terms.SizingTermsTests.test_profit_on_initial_margin_is_not_a_slot_limit
```

O resultado esperado é a prévia no destino selecionado, inclusive após bloqueio por versão e nova tentativa. O T8 conserva 15% de ROI, T16 conserva somente o prazo e a margem continua dividida em cinco vagas. Verificar também a recusa de stop por ROI e de ATR fora do contrato. A primeira divergência foi a interpretação da base de margem, antes do despacho ao controlador. A correção afeta a leitura e a confirmação do pedido, preservando a contabilidade e os parâmetros de execução.

## Registro de validação contínua

A matriz sem cache passou em 21/21 contratos com a suíte de 25 casos. Relatório `1af3e9ee4886b58b44e73e3709233d3c0e2fb44d32495b8a0397020d0221424a`, matriz `3dc6f46eda535fede7e080fadd0dead3f08f616312f522e929d99475a8fc9a63`. Depois dessa medição o registro recebeu a classificação explícita do teste de interface. O planejador e o contrato da matriz passaram nos 13 testes direcionados. A revisão final acrescenta o bloqueio de vencimento herdado por lote reaberto, a preservação do JSON original na segunda validação do pedido e a comparação automática de 24 combinações entre Factory, Paper e os codificadores simulados de Bybit e BingX. A suíte de execução passou em 633 testes, a de pesquisa em 259, a interface em 464 e o gateway em sete. Os testes direcionados do worker passaram em 51 casos do Monitor e 13 do Factory. A verificação do pacote tem relatório próprio. A revisão global inclui modificações anteriores a esta entrega. Faltam pares de revisões efetivas e observações de operação para a validação quantitativa contínua. Nenhuma autorização de negociação.
